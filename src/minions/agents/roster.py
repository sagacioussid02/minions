"""Roster builder — turns manifests + portfolio config into a list of MinionAgents.

Names come from:
  - Per-project agents:    ``projects/<name>.yaml`` ``agents:`` block
  - Shared (exec / specialist / audit): ``config/portfolio.yaml`` ``named_agents:`` block

Both blocks map ``role.value`` → name (single-seat) or list of names (multi-seat).
Excess seats beyond the named list fall back to ``<role>@<scope>#<idx>``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from minions.agents.base import MinionAgent
from minions.models.roles import ROLE_TITLES, CadenceProfile, Role

if TYPE_CHECKING:
    from minions.config.portfolio import PortfolioConfig
    from minions.models.manifest import Manifest


PER_PROJECT_TEMPLATE: list[Role] = [
    Role.PRODUCT_OWNER,
    Role.MANAGER,
    Role.PRINCIPAL,
    Role.TTL,
    Role.SR_ENGINEER,
    Role.SR_ENGINEER,
    Role.ENGINEER,
    Role.ENGINEER,
    Role.ENGINEER,
    Role.INTERN,
    Role.SR_DEVOPS,
    Role.SECURITY_CHAMPION,
]

SHARED_EXECUTIVE: list[Role] = [Role.CEO, Role.CTO, Role.MD, Role.ORG_OWNER]
SHARED_SPECIALIST: list[Role] = [Role.CLOUD_DEVOPS, Role.DEVSECOPS, Role.TEAM_ARCHITECT]
AUDIT: list[Role] = [
    Role.CHIEF_AUDITOR,
    Role.PROCESS_AUDITOR,
    Role.CODE_AUDITOR,
    Role.COST_AUDITOR,
    Role.DEVILS_ADVOCATE,
]


def _names_for(table: dict[str, str | list[str]], role: Role) -> list[str]:
    raw = table.get(role.value)
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    return [str(n) for n in raw]


def seats_for(role_value: str, project: str, tenant_id: str | None = None) -> int:
    """Return the seat count for ``role`` in ``project``. Default 1.

    Reads the project's manifest and counts how many slots
    ``project_role_slots`` produces for the role. Used by the
    refinement crew's load-balancer to enumerate per-seat candidate
    agent_ids. Cheap because manifests are tiny YAML files cached by
    ``load_active_manifests``.
    """
    from pathlib import Path

    from minions.models.manifest import load_active_manifests
    from minions.models.roles import Role as _Role

    # Lazy-resolve the manifest. If anything goes wrong (project not
    # active, manifest dir missing, etc.), fall back to singleton seat
    # so the load-balancer keeps working — same behaviour as today.
    try:
        repo_root = Path(__file__).resolve().parents[3]
        manifests = load_active_manifests(repo_root / "projects")
    except Exception:  # noqa: BLE001
        return 1
    # Tenant manifests are keyed "<tenant_id>:<project>" (first-user test M5:
    # the plain-name lookup always missed them, so a Lean team's two
    # engineers counted as one seat and the rest of the sprint sat
    # "unassigned — every eligible agent is at the WIP cap").
    manifest = (
        (manifests.get(f"{tenant_id}:{project}") if tenant_id else None)
        or manifests.get(project)
        or next((m for k, m in manifests.items() if k.lower() == project.lower()), None)
    )
    if manifest is None:
        return 1
    try:
        role_enum = _Role(role_value)
    except ValueError:
        return 1
    slots = project_role_slots(manifest)
    count = sum(1 for r in slots if r is role_enum)
    return max(count, 1)


def project_role_slots(manifest: Manifest) -> list[Role]:
    """The project's own seats as roles.

    With a chosen team (team-presets), exactly the team's project seats.
    Otherwise the manifest's team overrides applied to the per-project
    template. Multi-seat roles appear consecutively.
    """
    if manifest.crew_team is not None:
        from minions.team.seats import project_seats

        return [Role(s.role) for s in project_seats(manifest.crew_team, manifest.name)]
    roles = list(PER_PROJECT_TEMPLATE)
    if not manifest.team.intern:
        roles = [r for r in roles if r is not Role.INTERN]
    if not manifest.team.enable_security_champion:
        roles = [r for r in roles if r is not Role.SECURITY_CHAMPION]
    eng_template_count = sum(1 for r in roles if r is Role.ENGINEER)
    keep = manifest.team.engineers
    if keep < eng_template_count:
        new_roles: list[Role] = []
        kept = 0
        for r in roles:
            if r is Role.ENGINEER:
                if kept < keep:
                    new_roles.append(r)
                    kept += 1
            else:
                new_roles.append(r)
        roles = new_roles
    return roles


def build_project_agents(
    manifest: Manifest, cadence: CadenceProfile = "v0_frugal"
) -> list[MinionAgent]:
    """Build the per-project crew with display names from the manifest."""
    roles = project_role_slots(manifest)
    seat_counters: dict[Role, int] = {}
    out: list[MinionAgent] = []
    for role in roles:
        seat = seat_counters.get(role, 0)
        seat_counters[role] = seat + 1
        names = _names_for(manifest.agents, role)
        display_name = names[seat] if seat < len(names) else None
        out.append(
            MinionAgent.for_role(
                role,
                project=manifest.name,
                cadence=cadence,
                manifest=manifest,
                display_name=display_name,
                seat_index=seat,
            )
        )
    return out


def build_shared_agents(
    portfolio: PortfolioConfig,
    layer: list[Role],
    cadence: CadenceProfile = "v0_frugal",
) -> list[MinionAgent]:
    """Build a shared layer (executive / specialist / audit) with names from portfolio config.

    Each role gets at least one seat. Providing a list of names creates one
    seat per name (e.g., 2 Org Owners covering different project pairs).
    """
    out: list[MinionAgent] = []
    for role in layer:
        names = _names_for(portfolio.named_agents, role)
        seats = max(1, len(names))
        for seat in range(seats):
            display_name = names[seat] if seat < len(names) else None
            out.append(
                MinionAgent.for_role(
                    role,
                    project=None,
                    cadence=cadence,
                    display_name=display_name,
                    seat_index=seat,
                )
            )
    return out


def build_named_agent(
    role: Role,
    *,
    project: str | None,
    manifest: Manifest | None = None,
    portfolio: PortfolioConfig | None = None,
    seat: int = 0,
    cadence: CadenceProfile = "v0_frugal",
) -> MinionAgent:
    """Build a single agent, looking up its display name from the right registry.

    With the project's team chosen, a role the team has no seat for is built
    as its stand-in (team-presets D3), which says whose work it covers.
    """
    asked = role
    if manifest is not None and manifest.crew_team is not None:
        from minions.team.seats import acting_role

        role = acting_role(manifest.crew_team, role)
        if role is not asked:
            seat = 0
    if project is not None and manifest is not None:
        names = _names_for(manifest.agents, role)
    elif portfolio is not None:
        names = _names_for(portfolio.named_agents, role)
    else:
        names = []
    display_name = names[seat] if seat < len(names) else None
    agent = MinionAgent.for_role(
        role,
        project=project,
        cadence=cadence,
        manifest=manifest,
        display_name=display_name,
        seat_index=seat,
    )
    if role is not asked:
        agent.stands_in_for = asked
        agent.backstory = (
            f"{agent.backstory} This team has no {ROLE_TITLES[asked]}: "
            f"you also do the {ROLE_TITLES[asked]}'s work here."
        )
    return agent
