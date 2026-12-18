"""Production wiring for the direction meeting: each seat's model, the
meeting's transcript, and the inputs it reads. Everything here degrades:
a part that cannot be read is left out of the inputs, never invented."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from minions.direction.model import ProjectDirection
from minions.direction.session import Call, DirectionInputs, RecordTurns, Turn
from minions.direction.store import approved

if TYPE_CHECKING:
    from minions.baseline.store import BaselineStoreLike
    from minions.direction.store import DirectionStoreLike
    from minions.dossiers.accepted import _Lists as DossierLists
    from minions.models.decision import Decision
    from minions.models.manifest import Manifest
    from minions.onboarding.profile import ProjectProfile
    from minions.progress.store import SummaryStoreLike
    from minions.settings.model import Intent
    from minions.settings.store import SettingsStoreLike
    from minions.transcripts.store_factory import TranscriptStoreLike

logger = logging.getLogger(__name__)

CREW = "direction"
MAX_OUTPUT_TOKENS = 3_000
_ROLE_IN_CONVERSATION: dict[str, Any] = {
    "product_owner": "pitch", "cto": "pitch", "manager": "synthesis",
}  # fmt: skip


def seat_call(*, tenant_id: str, project: str) -> Call:
    """Each seat's own model with provider failover; spend attributed to the
    project. Tenant work never falls back to a free tier."""
    from crewai import LLM

    from minions.cost import clear_attribution, set_attribution
    from minions.crew_context.runtime import with_context
    from minions.llm import _temperature_kwargs
    from minions.llm_failover import build_failover_llm, load_config
    from minions.models.roles import Role, resolve_model_id
    from minions.secrets import get_anthropic_api_key

    api_key = get_anthropic_api_key()
    config = load_config()
    config.steps = [s for s in config.steps if s.get("kind") != "free"]
    llms: dict[str, Any] = {}

    def llm_for(seat: str) -> Any:
        if seat not in llms:
            model = resolve_model_id(Role(seat))
            temp: dict[str, Any] = dict(_temperature_kwargs(model, 0.3))
            primary = LLM(
                model=f"anthropic/{model}", api_key=api_key, max_tokens=MAX_OUTPUT_TOKENS, **temp
            )
            llms[seat] = build_failover_llm(
                primary, model_id=model, api_key=api_key, max_tokens=MAX_OUTPUT_TOKENS,
                temperature_kwargs=temp, config=config,
            )  # fmt: skip
        return llms[seat]

    def _call(seat: str, messages: list[dict[str, str]]) -> str:
        set_attribution(
            project=project, decision_id=f"direction-{project}", role=seat, tenant_id=tenant_id
        )
        try:
            payload: Any = with_context(messages, tenant_id=tenant_id, project=project)
            return str(llm_for(seat).call(payload))
        finally:
            clear_attribution()

    return _call


def transcript_recorder(tenant_id: str, store: TranscriptStoreLike) -> RecordTurns:
    """The meeting as transcript turns plus start and finish activity rows, so
    Meetings shows it with its three seats."""

    def record(run_id: str, project: str, turns: list[Turn]) -> None:
        from minions.activity import ActivityEntry, append
        from minions.models.roles import ROLE_TITLES, Role
        from minions.models.transcript import CrewTranscriptMessage

        start = datetime.now(UTC)
        base: dict[str, Any] = {
            "run_id": run_id,
            "crew": CREW,
            "project": project,
            "decision_id": "",
            "agents": tuple(dict.fromkeys(t.seat for t in turns)),
            "tenant_id": tenant_id,
        }
        append(ActivityEntry(timestamp=start, event="crew_started", **base))
        for i, t in enumerate(turns, start=1):
            store.save(
                CrewTranscriptMessage(
                    run_id=run_id,
                    project=project,
                    crew=CREW,
                    agent_role=t.seat,
                    agent_display_name=ROLE_TITLES[Role(t.seat)],
                    sequence=i,
                    role_in_conversation=_ROLE_IN_CONVERSATION[t.seat],
                    content=t.content,
                    created_at=start + timedelta(seconds=i),
                )  # fmt: skip
            )
        append(
            ActivityEntry(
                timestamp=start + timedelta(seconds=len(turns) + 1), event="crew_finished", **base
            )
        )

    return record


def baseline_lines(store: BaselineStoreLike, tenant_id: str, project: str) -> list[str]:
    b = store.get(tenant_id, project)
    if b is None:
        return []
    f = b.facts
    out = []
    if f.languages:
        out.append(
            "source files by extension: " + ", ".join(f"{k} {v}" for k, v in f.languages.items())
        )
    for label, value in (("tests", f.has_tests), ("a README", f.has_readme), ("CI", f.has_ci)):
        if value is not None:
            out.append(f"{'had' if value else 'had no'} {label}")
    if b.source == "reconstructed":
        out.append("(reconstructed from the repo before the first sprint proposal)")
    return out


def changed_lines(store: SummaryStoreLike, tenant_id: str, project: str) -> list[str]:
    s = store.get(tenant_id, project)
    if s is None:
        return []
    return [p.text for p in [*s.functional, *s.non_functional]]


def sprint_lines(decisions: Iterable[Decision], project: str, limit: int = 3) -> list[str]:
    mine = [
        d
        for d in decisions
        if d.project == project and d.sprint_number is not None and "[DRY RUN]" not in d.summary
    ]
    mine.sort(key=lambda d: d.sprint_number or 0, reverse=True)
    return [f"Sprint {d.sprint_number} ({d.status.value}): {d.summary}" for d in mine[:limit]]


def next_sprint(decisions: Iterable[Decision], project: str) -> int:
    nums = [
        d.sprint_number for d in decisions if d.project == project and d.sprint_number is not None
    ]
    return (max(nums) + 1) if nums else 0


def intent_for(store: SettingsStoreLike, tenant_id: str, project: str) -> Intent | None:
    """The owner's saved intent; None when nothing is saved or it is empty."""
    stored = store.get(tenant_id, project)
    if stored is None or stored.settings.intent.is_empty:
        return None
    return stored.settings.intent


def dossier_summary(store: DossierLists, project: str) -> list[str]:
    from minions.dossiers.accepted import accepted_dossier, summary_lines

    d = accepted_dossier(store, project)
    return summary_lines(d.markdown) if d is not None else []


def gather_inputs(
    *,
    tenant_id: str,
    manifest: Manifest,
    profile: ProjectProfile | None,
    decisions: list[Decision],
    baselines: BaselineStoreLike,
    summaries: SummaryStoreLike,
    directions: DirectionStoreLike,
    owner_reason: str | None = None,
    settings: SettingsStoreLike | None = None,
    dossiers: DossierLists | None = None,
) -> DirectionInputs:
    def part(f: Any, default: Any) -> Any:
        try:
            return f()
        except Exception as e:  # noqa: BLE001 - an unreadable part is left out
            logger.info("direction input skipped: %s", e)
            return default

    project = manifest.name
    current: ProjectDirection | None = part(
        lambda: r.body if (r := approved(directions.history(tenant_id, project))) else None, None
    )
    brief = [f"{k}: {v}" for k, v in manifest.launch_brief.lines] if manifest.launch_brief else []
    return DirectionInputs(
        project=project,
        starts_at_sprint=next_sprint(decisions, project),
        profile=profile,
        baseline=part(lambda: baseline_lines(baselines, tenant_id, project), []),
        changed=part(lambda: changed_lines(summaries, tenant_id, project), []),
        brief=brief,
        recent_sprints=sprint_lines(decisions, project),
        current=current,
        owner_reason=owner_reason,
        # ten-sprint-plan D3: the owner's intent and the accepted dossier.
        intent=part(lambda: intent_for(settings, tenant_id, project), None) if settings else None,
        dossier=part(lambda: dossier_summary(dossiers, project), []) if dossiers else [],
    )
