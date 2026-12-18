"""The owner's words for every setting, in one place.

The settings page, the emails and the crew's context all use these strings, so
the owner reads the same sentence wherever a setting is mentioned. The web
gets them generated to ``web/lib/generated/project-settings-wording.json``
(a drift test keeps the two in step).
"""

from __future__ import annotations

from typing import get_args

from minions.settings.model import (
    CONSENT_DAYS,
    ConsentState,
    DirectionPermission,
    MergePermission,
    SprintPlanPermission,
    StorageMode,
)

MERGE: dict[MergePermission, str] = {
    "owner_only": "I merge every pull request myself",
    "crew_low": "The crew merges low-risk pull requests; I merge the rest",
    "crew_low_medium": "The crew merges low- and medium-risk pull requests; I merge the rest",
}

# Said under the merge choices, whatever is chosen.
MERGE_HIGH_RISK = "High-risk pull requests always come to you."

SPRINT_PLANS: dict[SprintPlanPermission, str] = {
    "owner_approves": "I approve every sprint plan",
    "within_policy": "Run plans that stay within policy; I approve features",
}

DIRECTION: dict[DirectionPermission, str] = {
    "owner_approves": "I approve the project direction",
}

CONSENT: dict[ConsentState, str] = {
    "none": "Not given. The crew reviews and reports, and never merges on its own.",
    "active": f"Given for {CONSENT_DAYS} days. You are told about every merge.",
    "expired": "Ran out. The crew is back to review-only until you renew it.",
    "paused": "Paused. The crew still reviews and reports, and does not merge.",
}

NOT_SET_UP = "Not saved yet. These follow your project's current setup until you change one."

# Shown when the platform switch MINIONS_AUTONOMY is off.
AUTONOMY_OFF = (
    "Autonomous merges are off across Minions right now; your setting applies when they are on."
)

RISK: dict[str, str] = {"low": "low risk", "medium": "medium risk", "high": "high risk"}

# onboarding-v2 D4: only what is true about where the data lives.
STORAGE: dict[StorageMode, str] = {
    "minions_default": "Stored in Minions' database, encrypted at rest by our database provider.",
}
STORAGE_S3_UNAVAILABLE = "Your own S3 location: not available yet."

# ten-sprint-plan D1/D6: the owner's intent, and where a sprint's goal came from.
INTENT: dict[str, str] = {
    "vision": "Where you want the project to go",
    "targets": "What would make it a success",
    "sprint_goals": "Your goal for each of the next sprints",
    "empty": (
        "Nothing set. The crew works out goals from what the project does today and "
        "lists each guess as an assumption for you to check."
    ),
    "no_dates": "Name sprints, not dates.",
}
# team-presets D7: the owner's words for the team choice.
TEAM: dict[str, str] = {
    "lean": "Lean",
    "full": "Full",
    "lean_blurb": "A small crew: two engineers, a principal engineer and a product owner.",
    "full_blurb": "A bigger crew: three engineers and a manager, with a UI healthchecker.",
    "adjusted": "adjusted",
    "shared": "Shared across your projects",
    "not_chosen": "Choose a team. Until you do, the project keeps its current crew.",
    "cost": "More seats spend more of the project's budget each sprint.",
    "former": "Former crew",
    "engineers": "Engineers",
    "manager": "Engineering Manager",
    "security": "Security",
    "ui_healthchecker": "UI Healthchecker",
}

GOAL_SOURCE: dict[str, str] = {
    "owner": "Set by you",
    "confirmed": "Confirmed by you",
    "unconfirmed": "Not confirmed: chosen by the CTO, PO and PE",
}


def merge_scope(permission: MergePermission) -> str:
    """Which risks the crew may merge, for refusal reasons: "low risk only"."""
    return {
        "owner_only": "none (you merge every pull request)",
        "crew_low": "low risk only",
        "crew_low_medium": "low and medium risk",
    }[permission]


def wording_document() -> dict[str, object]:
    """What the web reads (``web/lib/generated/project-settings-wording.json``)."""
    for name, table, lit in (
        ("merge", MERGE, MergePermission),
        ("sprint_plans", SPRINT_PLANS, SprintPlanPermission),
        ("direction", DIRECTION, DirectionPermission),
        ("consent", CONSENT, ConsentState),
        ("storage", STORAGE, StorageMode),
    ):
        missing = set(get_args(lit)) - set(table)
        if missing:  # pragma: no cover - guarded by the drift test
            raise ValueError(f"{name} wording is missing {sorted(missing)}")
    return {
        "merge": dict(MERGE),
        "merge_high_risk": MERGE_HIGH_RISK,
        "sprint_plans": dict(SPRINT_PLANS),
        "direction": dict(DIRECTION),
        "consent": dict(CONSENT),
        "not_set_up": NOT_SET_UP,
        "autonomy_off": AUTONOMY_OFF,
        "risk": dict(RISK),
        "consent_days": CONSENT_DAYS,
        "storage": dict(STORAGE),
        "storage_s3_unavailable": STORAGE_S3_UNAVAILABLE,
        "intent": dict(INTENT),
        "goal_source": dict(GOAL_SOURCE),
        "team": dict(TEAM),
    }
