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

from minions.crew_context import lines as L  # noqa: N812
from minions.crew_context.model import CrewContext, Section, SectionKey, capped
from minions.crew_context.rules import escalation_lines, risk_lines

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

UNREADABLE = "Not available: the {what} could not be read. Ask before assuming anything about it."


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

    if src.dossiers is None:
        return Section("dossier", missing=UNREADABLE.format(what="dossier"))
    d = accepted_dossier(src.dossiers, m.name)
    if d is None:
        return Section("dossier", lines=["No accepted dossier yet."])
    lines = L.dossier_lines(published=m.dossier.publish, summary=summary_lines(d.markdown))
    return Section("dossier", lines, source=f"dossier {d.commit_sha[:7]}")


def _permissions(tenant_id: str | None, m: Manifest, src: ContextSources) -> Section:
    from minions.settings.derive import load_settings
    from minions.settings.model import consent_state

    loaded = load_settings(src.settings, tenant_id, m)
    p = loaded.settings.permissions
    lines = L.permissions_lines(p.model_dump(mode="json"), consent_state(p.consent))
    return Section("permissions", lines, source=L.permissions_source(loaded.source, loaded.version))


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
    assert d.sprint_number is not None
    lines = L.goal_lines(
        sprint=d.sprint_number, goal=plan.goal, goal_source=plan.goal_source,
        milestone=plan.milestone,
    )  # fmt: skip
    return Section("goal", lines, source=L.goal_source_label(str(d.id), d.status.value))


def _plan(tenant_id: str | None, m: Manifest, src: ContextSources) -> Section:
    from minions.direction.store import in_use

    if src.directions is None or not tenant_id:
        return Section("plan", missing=UNREADABLE.format(what="ten-sprint plan"))
    rec = in_use(src.directions.history(tenant_id, m.name))
    if rec is None:
        return Section("plan", lines=["No ten-sprint plan yet."])
    lines = L.plan_lines(rec.body.model_dump(mode="json"))
    return Section("plan", lines, source=L.plan_source(rec.version, rec.status))


def _names(m: Manifest) -> dict[str, str]:
    """Configured names by seat id (the agent names the roster gives)."""
    from minions.agents.roster import _names_for
    from minions.models.roles import Role
    from minions.team.seats import seat_id

    out: dict[str, str] = {}
    for role in Role:
        for i, name in enumerate(_names_for(m.agents, role)):
            out[seat_id(role.value, m.name, i)] = name
    return out


def _crew(m: Manifest) -> Section:
    from minions.models.roles import ROLE_TITLES, Role

    if m.crew_team is not None:
        team = m.crew_team.model_dump(mode="json")
        return Section(
            "crew", L.team_lines(team, m.name, _names(m)), source=L.team_source(m.crew_team.preset)
        )
    from minions.agents.roster import _names_for, project_role_slots

    seen: dict[Role, int] = {}
    lines = []
    for role in project_role_slots(m):
        i = seen.get(role, 0)
        seen[role] = i + 1
        names = _names_for(m.agents, role)
        name = names[i] if i < len(names) else None
        lines.append(f"{name + ', ' if name else ''}{ROLE_TITLES[role]}")
    return Section("crew", capped("crew", lines), source="the project's manifest crew")


# Review notes are claims about one PR's head, not facts about the project.
# Dec 25, ts-tally: PR #4 (never merged) renamed ``splitEqually`` to
# ``splitEvenly`` and was approved; its review notes became "knowledge", and
# every later reviewer of PR #6 requested changes because "crew learning
# records confirm index.ts exports splitEvenly". It doesn't, on main. The
# engineer's seat still learns from reviews through their themes
# (``learning.reviews.guidance_text``).
REVIEW_SOURCES = frozenset({"review", "pr_review"})


def _knowledge(m: Manifest, src: ContextSources) -> Section:
    if src.learning is None:
        return Section("knowledge", missing=UNREADABLE.format(what="crew's learning"))
    records = [
        {"fact": r.fact, "role": r.role, "confidence": r.confidence,
         "created_at": r.created_at.isoformat()}
        for r in src.learning.list_relevant(project=m.name, limit=200, include_global=False)
        if getattr(r, "source_type", None) not in REVIEW_SOURCES
    ][:50]  # fmt: skip
    return Section("knowledge", L.knowledge_lines(records), source="agent learning records")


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
