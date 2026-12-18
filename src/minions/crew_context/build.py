"""Assemble a project's context from its stored records (crew-context D1, D2).

The sources are passed in, so the builder is pure under test; ``sources_for``
builds them from the store factories. Every read is best effort: a section
whose record cannot be read says so (``missing``) and is never filled with a
default that would read as the project's fact.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from minions.crew_context.model import CrewContext, Section, SectionKey, capped
from minions.crew_context.rules import escalation_lines, risk_lines

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

UNREADABLE = "Not available: the {what} could not be read. Ask before assuming anything about it."
GOAL_SOURCE_WORDS = {
    "owner": "set by the owner",
    "confirmed": "confirmed by the owner",
    "unconfirmed": "not confirmed: chosen by the CTO, PO and PE",
}


@dataclass
class ContextSources:
    """Where each section is read from. None: that source is not available here."""

    settings: Any = None  # SettingsStoreLike
    dossiers: Any = None  # has list_for_project
    directions: Any = None  # DirectionStoreLike
    decisions: Callable[[], list[Decision]] | None = None
    learning: Any = None  # AgentLearningStoreLike


def _safe(key: SectionKey, what: str, fn: Callable[[], Section]) -> Section:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - one unreadable record never sinks the bundle
        logger.warning("crew context: %s unreadable: %s", what, e)
        return Section(key, missing=UNREADABLE.format(what=what))


def _dossier(m: Manifest, src: ContextSources) -> Section:
    from minions.dossiers.accepted import accepted_dossier, summary_lines
    from minions.dossiers.refresh import target_path_for

    if src.dossiers is None:
        return Section("dossier", missing=UNREADABLE.format(what="dossier"))
    d = accepted_dossier(src.dossiers, m.name)
    if d is None:
        return Section("dossier", lines=["No accepted dossier yet."])
    lines = [f"Kept in the repository at {target_path_for(m)}."] + summary_lines(d.markdown)
    return Section("dossier", capped("dossier", lines), source=f"dossier {d.commit_sha[:7]}")


def _permissions(tenant_id: str | None, m: Manifest, src: ContextSources) -> Section:
    from minions.settings.derive import load_settings
    from minions.settings.model import consent_state
    from minions.settings.wording import (
        CONSENT,
        DIRECTION,
        MERGE,
        MERGE_HIGH_RISK,
        SPRINT_PLANS,
    )

    loaded = load_settings(src.settings, tenant_id, m)
    p = loaded.settings.permissions
    lines = [
        f"Merges: {MERGE[p.merge]}. {MERGE_HIGH_RISK}",
        f"Consent to merge: {CONSENT[consent_state(p.consent)]}",
        f"Sprint plans: {SPRINT_PLANS[p.sprint_plans]}.",
        f"Direction: {DIRECTION[p.direction]}.",
    ]
    if p.issues.auto_approve:
        ready = ", ".join(f"{r.cls} up to {r.max_risk} risk" for r in p.issues.auto_approve)
        lines.append(f"Issues filed ready without the owner: {ready}.")
    if p.issues.never_auto_approve:
        lines.append(
            "Issues that always go to the owner: "
            + ", ".join(r.cls for r in p.issues.never_auto_approve)
            + "."
        )
    source = (
        f"project settings v{loaded.version}"
        if loaded.source == "saved"
        else "the project's setup (settings not saved yet)"
    )
    return Section("permissions", capped("permissions", lines), source=source)


def _plans(m: Manifest, src: ContextSources) -> list[Decision]:
    if src.decisions is None:
        raise RuntimeError("no decision store")
    return sorted(
        (
            d
            for d in src.decisions()
            if d.project == m.name
            and d.sprint_number is not None
            and d.structured_plan is not None
            and "[DRY RUN]" not in d.summary
            and (m.tenant_id is None or d.tenant_id in (None, m.tenant_id))
        ),
        key=lambda d: (int(d.sprint_number or 0), d.created_at),
        reverse=True,
    )


def _goal(m: Manifest, src: ContextSources) -> Section:
    plans = _plans(m, src)
    if not plans:
        return Section("goal", lines=["No sprint has been planned yet."])
    d = plans[0]
    plan = d.structured_plan
    assert plan is not None
    lines = [f"Sprint {d.sprint_number}: {plan.goal}"]
    if plan.goal_source:
        lines.append(f"The goal was {GOAL_SOURCE_WORDS[plan.goal_source]}.")
    if plan.milestone:
        lines.append(f"It serves the milestone {plan.milestone!r}.")
    status = d.status.value
    return Section("goal", capped("goal", lines), source=f"sprint plan {str(d.id)[:8]} ({status})")


def _plan(tenant_id: str | None, m: Manifest, src: ContextSources) -> Section:
    from minions.direction.store import in_use

    if src.directions is None or not tenant_id:
        return Section("plan", missing=UNREADABLE.format(what="ten-sprint plan"))
    rec = in_use(src.directions.history(tenant_id, m.name))
    if rec is None:
        return Section("plan", lines=["No ten-sprint plan yet."])
    d = rec.body
    label = "approved" if rec.status == "approved" else "draft, not approved yet"
    lines = [f"Vision: {d.vision}"]
    for ms in d.milestones:
        lo = d.starts_at_sprint + ms.sprints[0] - 1
        hi = d.starts_at_sprint + ms.sprints[1] - 1
        lines.append(f"{ms.name} (sprints {lo} to {hi}): {ms.theme}")
    return Section("plan", capped("plan", lines), source=f"direction v{rec.version}, {label}")


def _crew(m: Manifest) -> Section:
    from minions.agents.roster import _names_for
    from minions.models.roles import ROLE_TITLES, Role

    if m.crew_team is None:
        from minions.agents.roster import project_role_slots

        roles = project_role_slots(m)
        seen: dict[Role, int] = {}
        lines = []
        for role in roles:
            i = seen.get(role, 0)
            seen[role] = i + 1
            names = _names_for(m.agents, role)
            name = names[i] if i < len(names) else None
            lines.append(f"{name + ', ' if name else ''}{ROLE_TITLES[role]}")
        return Section("crew", capped("crew", lines), source="the project's manifest crew")

    from minions.team.presets import SEATS, STAND_IN
    from minions.team.seats import seat_on, seats

    team = m.crew_team
    lines = []
    for s in seats(team, m.name):
        names = _names_for(m.agents, Role(s.role)) if s.scope == "project" else []
        name = names[s.index] if s.index < len(names) else None
        where = " (shared across the owner's projects)" if s.scope == "shared" else ""
        lines.append(f"{name + ', ' if name else ''}{s.title}{where}")
    for kind, stand_in in STAND_IN.items():
        if not seat_on(team, kind) and stand_in is not None:
            lines.append(
                f"No {SEATS[kind]['title']} on this team: the {SEATS[stand_in]['title']} "
                f"does that work."
            )
    return Section("crew", capped("crew", lines), source=f"team: {team.preset}")


def _knowledge(m: Manifest, src: ContextSources) -> Section:
    if src.learning is None:
        return Section("knowledge", missing=UNREADABLE.format(what="crew's learning"))
    records = [
        r
        for r in src.learning.list_relevant(project=m.name, limit=50, include_global=False)
        if r.confidence in ("high", "medium")
    ]
    records.sort(key=lambda r: r.created_at, reverse=True)
    lines = [f"{r.fact} ({r.role})" for r in records]
    return Section("knowledge", capped("knowledge", lines), source="agent learning records")


def build_context(tenant_id: str | None, m: Manifest, src: ContextSources) -> CrewContext:
    """All eight sections, in order, from the stored records."""
    sections = [
        _safe("dossier", "dossier", lambda: _dossier(m, src)),
        _safe("permissions", "settings", lambda: _permissions(tenant_id, m, src)),
        Section("risk", risk_lines(), source="the merge gate's risk checks"),
        _safe("goal", "sprint plans", lambda: _goal(m, src)),
        _safe("plan", "ten-sprint plan", lambda: _plan(tenant_id, m, src)),
        _safe("crew", "crew", lambda: _crew(m)),
        _safe("knowledge", "crew's learning", lambda: _knowledge(m, src)),
        Section("escalation", escalation_lines(), source="the question and merge rules"),
    ]
    return CrewContext(m.name, sections)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def sources_for() -> ContextSources:
    """The store factories, each best effort (a missing store becomes a missing section)."""
    local = repo_root() / "data" / "local"

    def _try(make: Callable[[], Any]) -> Any:
        try:
            return make()
        except Exception as e:  # noqa: BLE001
            logger.warning("crew context: a store is unavailable: %s", e)
            return None

    from minions.approval.store_factory import make_decision_store
    from minions.direction.store_factory import make_direction_store
    from minions.dossiers.store_factory import make_dossier_store
    from minions.learning.store_factory import make_agent_learning_store
    from minions.settings.store_factory import make_settings_store

    decisions = _try(lambda: make_decision_store(local / "decisions.json"))
    return ContextSources(
        settings=_try(make_settings_store),
        dossiers=_try(lambda: make_dossier_store(local / "dossier_drafts.json")),
        directions=_try(make_direction_store),
        decisions=(decisions.list_all if decisions is not None else None),
        learning=_try(lambda: make_agent_learning_store(local / "agent_learning.json")),
    )


def context_for(m: Manifest) -> CrewContext:
    """The project's context from the configured stores."""
    from minions.runs.api import resolve_tenant

    return build_context(resolve_tenant(m.tenant_id), m, sources_for())
