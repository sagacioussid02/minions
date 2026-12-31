"""Role registry, model tiers, and role -> tier resolution."""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum
from typing import Literal


class ModelTier(StrEnum):
    """Anthropic model tiers used across the org."""

    OPUS = "claude-opus-4-7"
    SONNET = "claude-sonnet-4-6"
    HAIKU = "claude-haiku-4-5-20251001"


class Role(StrEnum):
    # Executive layer
    CEO = "ceo"
    CTO = "cto"
    MD = "managing_director"
    ORG_OWNER = "org_owner"

    # Specialist layer (shared across all projects)
    CLOUD_DEVOPS = "cloud_devops"
    DEVSECOPS = "devsecops"
    TEAM_ARCHITECT = "team_architect"

    # Per-project team
    PRODUCT_OWNER = "product_owner"
    MANAGER = "manager"
    PRINCIPAL = "principal_engineer"
    TTL = "tech_team_lead"
    SR_ENGINEER = "senior_engineer"
    ENGINEER = "engineer"
    INTERN = "intern"
    SR_DEVOPS = "senior_devops"
    SECURITY_CHAMPION = "security_champion"

    # Audit & Challenge layer (independent — reports to operator)
    CHIEF_AUDITOR = "chief_auditor"
    PROCESS_AUDITOR = "process_auditor"
    CODE_AUDITOR = "code_auditor"
    COST_AUDITOR = "cost_auditor"
    DEVILS_ADVOCATE = "devils_advocate"

    # Extended catalog (added on demand via team_composition Decision Records)
    QA_ENGINEER = "qa_engineer"
    TEST_ARCHITECT = "test_architect"
    PERFORMANCE_ENGINEER = "performance_engineer"
    DATA_ENGINEER = "data_engineer"
    DOCUMENTATION_ENGINEER = "documentation_engineer"

    # team-presets: a seat (shared), doing Site Sentry's checks.
    UI_HEALTHCHECKER = "ui_healthchecker"


# Target tier mapping (full-budget end-state).
TARGET_TIER: dict[Role, ModelTier] = {
    Role.CEO: ModelTier.OPUS,
    Role.CTO: ModelTier.OPUS,
    Role.MD: ModelTier.OPUS,
    Role.ORG_OWNER: ModelTier.SONNET,
    Role.CLOUD_DEVOPS: ModelTier.SONNET,
    Role.DEVSECOPS: ModelTier.SONNET,
    Role.TEAM_ARCHITECT: ModelTier.OPUS,
    Role.PRODUCT_OWNER: ModelTier.SONNET,
    Role.MANAGER: ModelTier.SONNET,
    Role.PRINCIPAL: ModelTier.OPUS,
    Role.TTL: ModelTier.SONNET,
    Role.SR_ENGINEER: ModelTier.SONNET,
    Role.ENGINEER: ModelTier.HAIKU,
    Role.INTERN: ModelTier.HAIKU,
    Role.SR_DEVOPS: ModelTier.SONNET,
    Role.SECURITY_CHAMPION: ModelTier.SONNET,
    Role.CHIEF_AUDITOR: ModelTier.SONNET,
    Role.PROCESS_AUDITOR: ModelTier.HAIKU,
    Role.CODE_AUDITOR: ModelTier.SONNET,
    Role.COST_AUDITOR: ModelTier.HAIKU,
    Role.DEVILS_ADVOCATE: ModelTier.SONNET,
    Role.QA_ENGINEER: ModelTier.HAIKU,
    Role.TEST_ARCHITECT: ModelTier.SONNET,
    Role.PERFORMANCE_ENGINEER: ModelTier.SONNET,
    Role.DATA_ENGINEER: ModelTier.SONNET,
    Role.DOCUMENTATION_ENGINEER: ModelTier.HAIKU,
    Role.UI_HEALTHCHECKER: ModelTier.HAIKU,
}


# v0 frugal override — drops Opus to Sonnet for cost discipline ($15-30/mo total).
V0_FRUGAL_OVERRIDE: dict[Role, ModelTier] = {
    role: (ModelTier.SONNET if tier is ModelTier.OPUS else tier)
    for role, tier in TARGET_TIER.items()
}


CadenceProfile = Literal["v0_frugal", "v1_balanced", "v2_full"]


def resolve_tier(
    role: Role,
    cadence: CadenceProfile = "v0_frugal",
    overrides: dict[Role, ModelTier] | None = None,
) -> ModelTier:
    """Resolve the model tier for a role under a cadence profile.

    Precedence: per-role override > cadence profile > target spec.
    """
    if overrides and role in overrides:
        return overrides[role]
    if cadence == "v0_frugal":
        return V0_FRUGAL_OVERRIDE[role]
    return TARGET_TIER[role]


# --- Model registry: ROLE -> provider + model ID, env-overridable -----------

#: Prefix for the per-role environment override, e.g. ``MODEL_ENGINEER``.
MODEL_ENV_PREFIX = "MODEL_"

_TIER_BY_NAME: dict[str, ModelTier] = {
    "haiku": ModelTier.HAIKU,
    "sonnet": ModelTier.SONNET,
    "opus": ModelTier.OPUS,
}


def tier_from_name(name: str) -> ModelTier | None:
    """Map a tier nickname (``haiku``/``sonnet``/``opus``) to its tier, or None."""
    return _TIER_BY_NAME.get(name.strip().lower())


def model_env_var(role: Role) -> str:
    """Environment variable that overrides one role's model, e.g. ``MODEL_ENGINEER``."""
    return f"{MODEL_ENV_PREFIX}{role.value.upper()}"


def resolve_model_id(
    role: Role,
    cadence: CadenceProfile = "v0_frugal",
    overrides: dict[Role, ModelTier] | None = None,
    tier: ModelTier | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the Anthropic model ID a role actually runs on.

    Precedence: ``MODEL_<ROLE>`` env var > explicit ``tier`` (e.g. the
    manifest-resolved tier already on a ``MinionAgent``) > per-role
    ``overrides`` > cadence profile > target spec.

    The env value is either a tier nickname (``haiku``/``sonnet``/``opus``)
    or a full model ID (e.g. ``claude-sonnet-4-6``), passed through verbatim.
    A blank env value is ignored.

    Defaults preserve current behavior exactly — this is a refactor, not a
    model swap.
    """
    source = os.environ if env is None else env
    raw = (source.get(model_env_var(role)) or "").strip()
    if raw:
        named = tier_from_name(raw)
        return named.value if named is not None else raw
    if tier is not None:
        return tier.value
    return resolve_tier(role, cadence=cadence, overrides=overrides).value


# --- Teams and titles: who a crew member is, for the owner (project-direction C2)


class Team(StrEnum):
    """The layer a role sits in, as the owner sees it."""

    LEADERSHIP = "leadership"
    PLATFORM = "platform"
    PROJECT = "project"
    AUDIT = "audit"
    SPECIALISTS = "specialists"


TEAM_LABELS: dict[Team, str] = {
    Team.LEADERSHIP: "Leadership",
    Team.PLATFORM: "Platform team",
    Team.PROJECT: "Project team",
    Team.AUDIT: "Audit team",
    Team.SPECIALISTS: "Specialists",
}

TEAM_OF: dict[Role, Team] = {
    Role.CEO: Team.LEADERSHIP,
    Role.CTO: Team.LEADERSHIP,
    Role.MD: Team.LEADERSHIP,
    Role.ORG_OWNER: Team.LEADERSHIP,
    Role.CLOUD_DEVOPS: Team.PLATFORM,
    Role.DEVSECOPS: Team.PLATFORM,
    Role.TEAM_ARCHITECT: Team.PLATFORM,
    Role.PRODUCT_OWNER: Team.PROJECT,
    Role.MANAGER: Team.PROJECT,
    Role.PRINCIPAL: Team.PROJECT,
    Role.TTL: Team.PROJECT,
    Role.SR_ENGINEER: Team.PROJECT,
    Role.ENGINEER: Team.PROJECT,
    Role.INTERN: Team.PROJECT,
    Role.SR_DEVOPS: Team.PROJECT,
    Role.SECURITY_CHAMPION: Team.PROJECT,
    Role.CHIEF_AUDITOR: Team.AUDIT,
    Role.PROCESS_AUDITOR: Team.AUDIT,
    Role.CODE_AUDITOR: Team.AUDIT,
    Role.COST_AUDITOR: Team.AUDIT,
    Role.DEVILS_ADVOCATE: Team.AUDIT,
    Role.QA_ENGINEER: Team.SPECIALISTS,
    Role.TEST_ARCHITECT: Team.SPECIALISTS,
    Role.PERFORMANCE_ENGINEER: Team.SPECIALISTS,
    Role.DATA_ENGINEER: Team.SPECIALISTS,
    Role.DOCUMENTATION_ENGINEER: Team.SPECIALISTS,
    Role.UI_HEALTHCHECKER: Team.SPECIALISTS,
}

ROLE_TITLES: dict[Role, str] = {
    Role.CEO: "CEO",
    Role.CTO: "CTO",
    Role.MD: "Managing Director",
    Role.ORG_OWNER: "Org Owner",
    Role.CLOUD_DEVOPS: "Cloud DevOps",
    Role.DEVSECOPS: "DevSecOps",
    Role.TEAM_ARCHITECT: "Team Architect",
    Role.PRODUCT_OWNER: "Product Owner",
    Role.MANAGER: "Engineering Manager",
    Role.PRINCIPAL: "Principal Engineer",
    Role.TTL: "Tech Team Lead",
    Role.SR_ENGINEER: "Senior Engineer",
    Role.ENGINEER: "Engineer",
    Role.INTERN: "Intern",
    Role.SR_DEVOPS: "Senior DevOps",
    Role.SECURITY_CHAMPION: "Security Champion",
    Role.CHIEF_AUDITOR: "Chief Auditor",
    Role.PROCESS_AUDITOR: "Process Auditor",
    Role.CODE_AUDITOR: "Code Auditor",
    Role.COST_AUDITOR: "Cost Auditor",
    Role.DEVILS_ADVOCATE: "Devil's Advocate",
    Role.QA_ENGINEER: "QA Engineer",
    Role.TEST_ARCHITECT: "Test Architect",
    Role.PERFORMANCE_ENGINEER: "Performance Engineer",
    Role.DATA_ENGINEER: "Data Engineer",
    Role.DOCUMENTATION_ENGINEER: "Documentation Engineer",
    Role.UI_HEALTHCHECKER: "UI Healthchecker",
}


def crew_role(value: str) -> Role | None:
    """The crew role a raw role string names, or None (a system process)."""
    try:
        return Role(value)
    except ValueError:
        return None


def role_teams_document() -> dict[str, dict[str, str]]:
    """The copy the web reads (``web/lib/generated/role-teams.json``)."""
    return {
        role.value: {"title": ROLE_TITLES[role], "team": TEAM_LABELS[TEAM_OF[role]]}
        for role in Role
    }
