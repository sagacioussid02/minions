"""A stored team as seats (team-presets D2, D3).

``seats`` is one project's crew; ``workspace_seats`` is the whole roster, with
each shared seat once. A seat's id is the agent name the runtime gives its
role (``engineer@proj#1``, ``qa_engineer@org``), so a profile, its activity
and its transcripts stay with the seat when the team changes (D5).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from minions.models.roles import Role
from minions.settings.model import TeamSettings
from minions.team.presets import (
    DEFAULT_PRESET,
    ENGINEERS_MAX,
    ENGINEERS_MIN,
    LEADERSHIP_ROLES,
    PRESETS,
    SEATS,
    STAND_IN,
    SeatKind,
    SeatScope,
)


@dataclass(frozen=True)
class Seat:
    id: str
    kind: SeatKind
    title: str
    role: str
    scope: SeatScope
    project: str | None
    index: int


def seat_id(role: str, project: str | None, index: int = 0) -> str:
    """The agent name ``MinionAgent.for_role`` gives this role and seat."""
    suffix = f"#{index}" if index > 0 else ""
    return f"{role}@{project if project else 'org'}{suffix}"


def seat_on(team: TeamSettings, kind: SeatKind) -> bool:
    if SEATS[kind]["required"]:
        return True
    if kind == "manager":
        return team.manager
    if kind == "security":
        return team.security
    if kind == "ui_healthchecker":
        return team.ui_healthchecker
    return True


def _make(kind: SeatKind, project: str | None, index: int = 0) -> Seat:
    spec = SEATS[kind]
    return Seat(
        id=seat_id(spec["role"], project, index),
        kind=kind,
        title=spec["title"],
        role=spec["role"],
        scope=spec["scope"],
        project=project,
        index=index,
    )


def project_seats(team: TeamSettings, project: str) -> list[Seat]:
    """The project's own seats, in console order."""
    out: list[Seat] = []
    for kind, spec in SEATS.items():
        if spec["scope"] != "project" or not seat_on(team, kind):
            continue
        count = team.engineers if kind == "engineer" else 1
        out.extend(_make(kind, project, i) for i in range(count))
    return out


def shared_seats(team: TeamSettings) -> list[Seat]:
    return [
        _make(kind, None)
        for kind, spec in SEATS.items()
        if spec["scope"] == "shared" and seat_on(team, kind)
    ]


def seats(team: TeamSettings, project: str) -> list[Seat]:
    """Everyone who works on the project: its own seats, then the shared ones."""
    return project_seats(team, project) + shared_seats(team)


def workspace_seats(teams: Mapping[str, TeamSettings]) -> list[Seat]:
    """The roster: each project's seats, then each shared seat once."""
    out: list[Seat] = []
    for project in sorted(teams):
        out.extend(project_seats(teams[project], project))
    shared: dict[SeatKind, Seat] = {}
    for project in sorted(teams):
        for s in shared_seats(teams[project]):
            shared.setdefault(s.kind, s)
    out.extend(shared[k] for k in SEATS if k in shared)
    return out


def seat_of(role: str) -> SeatKind | None:
    """The seat that does this role's work; None for leadership or an unknown role."""
    if role in LEADERSHIP_ROLES:
        return None
    for kind, spec in SEATS.items():
        if role in spec["roles"]:
            return kind
    return None


def acting_role(team: TeamSettings | None, role: Role) -> Role:
    """The role a step written for ``role`` runs as on this team (D3).

    No team: today's behaviour, the role itself. A seat the team lacks hands
    its steps to its stand-in. A seat with no stand-in keeps the role: the
    caller checks ``seat_on`` and runs the work as a system job instead.
    """
    if team is None:
        return role
    kind = seat_of(role.value)
    if kind is None or seat_on(team, kind):
        return role
    stand_in = STAND_IN.get(kind)
    return Role(SEATS[stand_in]["role"]) if stand_in is not None else role


def is_adjusted(team: TeamSettings) -> bool:
    """True when the seats differ from the preset's."""
    p = PRESETS[team.preset]
    return (
        team.engineers != p["engineers"]
        or team.manager != p["manager"]
        or team.security != p["security"]
        or team.ui_healthchecker != p["ui_healthchecker"]
    )


def team_document() -> dict[str, object]:
    """What the web reads (``web/lib/generated/team-presets.json``)."""
    return {
        "default_preset": DEFAULT_PRESET,
        "engineers": {"min": ENGINEERS_MIN, "max": ENGINEERS_MAX},
        "presets": {k: dict(v) for k, v in PRESETS.items()},
        "seats": {k: dict(v) for k, v in SEATS.items()},
        "leadership": list(LEADERSHIP_ROLES),
        "stand_in": dict(STAND_IN),
    }
