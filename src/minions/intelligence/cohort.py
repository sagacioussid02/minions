"""Who company knowledge is on for (company-knowledge K-0).

Two settings, read at every entry point and again inside the commit:

* ``MINIONS_INTELLIGENCE_COHORT``: a comma list of ``<tenant uuid>:<project
  uuid>`` keys. Unset, empty or any malformed entry means no project is in the
  cohort; a malformed list is reported and never partly applied. No wildcard.
* ``MINIONS_INTELLIGENCE_REFRESH``: ``off`` stops every refresh and planning
  read. Unset or ``on`` leaves the cohort in effect; any other value is
  malformed and fails closed (treated as ``off``, and reported).

A project is enabled only when it is in a well-formed cohort and the switch
is not off. This module only reads the environment; changing either setting
is the owner's (or Muse's on his recorded word).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from uuid import UUID

COHORT = "MINIONS_INTELLIGENCE_COHORT"
SWITCH = "MINIONS_INTELLIGENCE_REFRESH"


@dataclass(frozen=True)
class CohortState:
    """The settings as read now. ``problem`` names a malformed setting."""

    keys: frozenset[tuple[str, str]]
    switch_on: bool
    problem: str | None = None


def _uuid(text: str) -> str | None:
    try:
        return str(UUID(text.strip()))
    except (ValueError, AttributeError):
        return None


def read_state(env: dict[str, str] | None = None) -> CohortState:
    """Parse both settings. Never raises."""
    e = os.environ if env is None else env
    problems: list[str] = []
    raw_switch = (e.get(SWITCH) or "").strip().lower()
    if raw_switch in ("", "on"):
        switch_on = True
    elif raw_switch == "off":
        switch_on = False
    else:
        switch_on = False
        problems.append(f"{SWITCH} is not 'on' or 'off', so refresh is treated as off")
    keys: set[tuple[str, str]] = set()
    raw = (e.get(COHORT) or "").strip()
    if raw:
        for entry in raw.split(","):
            parts = entry.strip().split(":")
            tenant = _uuid(parts[0]) if len(parts) == 2 else None
            project = _uuid(parts[1]) if len(parts) == 2 else None
            if tenant is None or project is None:
                problems.append(
                    f"{COHORT} has an entry that is not '<tenant uuid>:<project uuid>', "
                    "so no project is in the cohort"
                )
                keys = set()
                break
            keys.add((tenant, project))
    return CohortState(frozenset(keys), switch_on, "; ".join(problems) or None)


def enabled(
    tenant_id: str | None, project_id: str | None, env: dict[str, str] | None = None
) -> tuple[bool, str]:
    """(enabled, why not) for one project, read now."""
    state = read_state(env)
    if not state.switch_on:
        return False, state.problem or f"{SWITCH} is off"
    if tenant_id is None or project_id is None:
        return False, "no project identity"
    t, p = _uuid(tenant_id), _uuid(project_id)
    if t is None or p is None:
        return False, "no project identity"
    if (t, p) not in state.keys:
        return False, state.problem or "the project is not in the cohort"
    return True, ""


def enabled_projects(tenant_id: str, env: dict[str, str] | None = None) -> list[str]:
    """The tenant's enabled project ids (empty when the switch is off)."""
    state = read_state(env)
    t = _uuid(tenant_id)
    if not state.switch_on or t is None:
        return []
    return sorted(p for (tt, p) in state.keys if tt == t)


__all__ = ["COHORT", "SWITCH", "CohortState", "enabled", "enabled_projects", "read_state"]
