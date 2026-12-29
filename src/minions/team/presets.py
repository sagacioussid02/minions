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
    # What the seat does, in the member's own words (their hello, D6).
    does: str


# Order is the order the console lists seats in.
SEATS: dict[SeatKind, SeatSpec] = {
    "product_owner": {
        "title": "Product Owner",
        "scope": "project",
        "role": "product_owner",
        "roles": ["product_owner", "documentation_engineer"],
        "required": True,
        "does": "I turn your goals into sprint plans and keep the work tied to them.",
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
        "does": "I own the design and the technical calls, and review the risky changes.",
    },
    "manager": {
        "title": "Engineering Manager",
        "scope": "project",
        "role": "manager",
        "roles": ["manager"],
        "required": False,
        "does": "I run the sprint: who does what, and that it lands.",
    },
    "engineer": {
        "title": "Engineer",
        "scope": "project",
        "role": "engineer",
        "roles": ["engineer", "senior_engineer", "intern", "performance_engineer", "data_engineer"],
        "required": True,
        "does": "I build what the sprint plan asks for and open the pull requests.",
    },
    "qa": {
        "title": "QA Engineer",
        "scope": "shared",
        "role": "qa_engineer",
        "roles": ["qa_engineer", "test_architect"],
        "required": True,
        "does": "I check that each change works and is tested before it merges.",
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
        "does": "I audit every sprint: real merged work that serves the goal.",
    },
    "security": {
        "title": "Security",
        "scope": "shared",
        "role": "security_champion",
        "roles": ["security_champion", "devsecops"],
        "required": False,
        "does": "I review changes for security problems before they merge.",
    },
    "ui_healthchecker": {
        "title": "UI Healthchecker",
        "scope": "shared",
        "role": "ui_healthchecker",
        "roles": ["ui_healthchecker"],
        "required": False,
        "does": "I watch the live site and tell you when it breaks.",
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
