"""The two presets and the seat catalog (team-presets D1, D2).

Pure data with no imports from the rest of minions, so the settings model can
use it without a cycle. ``seats.py`` turns a stored team into seats.
"""

from __future__ import annotations

from typing import Literal, TypedDict

PresetName = Literal["lean", "full"]
SeatKind = Literal[
    "product_owner",
    "principal_engineer",
    "manager",
    "engineer",
    "qa",
    "auditor",
    "security",
    "ui_healthchecker",
]
SeatScope = Literal["project", "shared"]

ENGINEERS_MIN = 1
ENGINEERS_MAX = 5


class PresetSeats(TypedDict):
    engineers: int
    manager: bool
    security: bool
    ui_healthchecker: bool


PRESETS: dict[PresetName, PresetSeats] = {
    "lean": {"engineers": 2, "manager": False, "security": True, "ui_healthchecker": False},
    "full": {"engineers": 3, "manager": True, "security": False, "ui_healthchecker": True},
}

DEFAULT_PRESET: PresetName = "lean"


class SeatSpec(TypedDict):
    title: str
    scope: SeatScope
    # The role the seat runs as; its agent name is the seat's id.
    role: str
    # Every role whose work this seat does (activity under these is the seat's).
    roles: list[str]
    # Always on, whatever the team.
    required: bool


# Order is the order the console lists seats in.
SEATS: dict[SeatKind, SeatSpec] = {
    "product_owner": {
        "title": "Product Owner",
        "scope": "project",
        "role": "product_owner",
        "roles": ["product_owner", "documentation_engineer"],
        "required": True,
    },
    "principal_engineer": {
        "title": "Principal Engineer",
        "scope": "project",
        "role": "principal_engineer",
        "roles": [
            "principal_engineer",
            "tech_team_lead",
            "team_architect",
            "cloud_devops",
            "senior_devops",
        ],
        "required": True,
    },
    "manager": {
        "title": "Engineering Manager",
        "scope": "project",
        "role": "manager",
        "roles": ["manager"],
        "required": False,
    },
    "engineer": {
        "title": "Engineer",
        "scope": "project",
        "role": "engineer",
        "roles": ["engineer", "senior_engineer", "intern", "performance_engineer", "data_engineer"],
        "required": True,
    },
    "qa": {
        "title": "QA Engineer",
        "scope": "shared",
        "role": "qa_engineer",
        "roles": ["qa_engineer", "test_architect"],
        "required": True,
    },
    "auditor": {
        "title": "Auditor",
        "scope": "shared",
        "role": "chief_auditor",
        "roles": [
            "chief_auditor",
            "process_auditor",
            "code_auditor",
            "cost_auditor",
            "devils_advocate",
        ],
        "required": True,
    },
    "security": {
        "title": "Security",
        "scope": "shared",
        "role": "security_champion",
        "roles": ["security_champion", "devsecops"],
        "required": False,
    },
    "ui_healthchecker": {
        "title": "UI Healthchecker",
        "scope": "shared",
        "role": "ui_healthchecker",
        "roles": ["ui_healthchecker"],
        "required": False,
    },
}

# Leadership is outside the presets (leadership-kpis owns it).
LEADERSHIP_ROLES: tuple[str, ...] = ("ceo", "cto", "managing_director", "org_owner")

# A step for a seat the team lacks runs as this seat (D3). None: no stand-in;
# the work runs as a system job, as it did before the seat existed.
STAND_IN: dict[SeatKind, SeatKind | None] = {
    "manager": "principal_engineer",
    "security": "principal_engineer",
    "ui_healthchecker": None,
}
