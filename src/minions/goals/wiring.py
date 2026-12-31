"""Production wiring for settling sprint goals (ten-sprint-plan D5).

Every part degrades: what cannot be read is left out of the inputs, never
invented. A goal then has less to stand on, and with nothing at all the PO
drafts none (planning goes ahead without one)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from minions.goals.settle import (
    MANAGER,
    GoalDeps,
    GoalInputs,
    RecordTurns,
    Turn,
)

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.manifest import Manifest
    from minions.models.question import QuestionRecord

logger = logging.getLogger(__name__)

CREW = "sprint_goal"


def _part(f: Callable[[], Any], default: Any) -> Any:
    try:
        return f()
    except Exception as e:  # noqa: BLE001 - an unreadable part is left out
        logger.info("sprint goal input skipped: %s", e)
        return default


def sprint_rows(decisions: Iterable[Decision], project: str) -> list[tuple[int, str]]:
    """(sprint_number, status) of the project's real sprint plans."""
    return [
        (int(d.sprint_number), d.status.value)
        for d in decisions
        if d.project == project and d.sprint_number is not None and "[DRY RUN]" not in d.summary
    ]


def milestone_line(direction: Any, sprint: int) -> str | None:
    if direction is None:
        return None
    m = direction.body.milestone_for(sprint)
    if m is None:
        return None
    outcomes = "; ".join(m.outcomes)
    return f"{m.name}: {m.theme}" + (f" (outcomes: {outcomes})" if outcomes else "")


def audit_line(audit: Any) -> str | None:
    if audit is None:
        return None
    reasons = "; ".join(
        str(r.get("text") or r.get("reason") or "") for r in (audit.reasons or [])[:3]
    ).strip("; ")
    head = f"Sprint {audit.sprint_number}" if audit.sprint_number is not None else "Last sprint"
    return f"{head} audit: {audit.verdict}" + (f" ({reasons})" if reasons else "")


def merge_lines(runs: Iterable[Any], tenant_id: str | None, limit: int = 8) -> list[str]:
    merged = [
        r
        for r in runs
        if r.pr_state == "merged" and (tenant_id is None or r.tenant_id in (None, tenant_id))
    ]
    merged.sort(key=lambda r: r.merged_at or r.completed_at, reverse=True)
    return [
        f"PR #{r.pr_number} merged" + (f" ({r.branch_name})" if r.branch_name else "")
        for r in merged[:limit]
    ]


def transcript_recorder(tenant_id: str, store: Any) -> RecordTurns:
    """The meeting as transcript turns, so Meetings shows it with its seats."""

    def record(run_id: str, project: str, turns: list[Turn]) -> None:
        from minions.models.roles import ROLE_TITLES, Role
        from minions.models.transcript import CrewTranscriptMessage

        start = datetime.now(UTC)
        for i, t in enumerate(turns, start=1):
            store.save(
                CrewTranscriptMessage(
                    run_id=run_id,
                    project=project,
                    crew=CREW,
                    agent_role=t.seat,
                    agent_display_name=ROLE_TITLES[Role(t.seat)],
                    sequence=i,
                    role_in_conversation="synthesis" if t.seat == MANAGER else "review",
                    content=t.content,
                    created_at=start + timedelta(seconds=i),
                )
            )

    return record


def goal_deps(
    *,
    manifest: Manifest,
    tenant_id: str,
    decisions: Callable[[], list[Decision]],
    settings: Any,
    directions: Any,
    dossiers: Any,
    audits: Any,
    runs: Any,
    questions: Any,
    call: Any,
    record_turns: RecordTurns | None,
) -> GoalDeps:
    project = manifest.name

    def intent() -> Any:
        stored = _part(lambda: settings.get(tenant_id, project), None)
        return None if stored is None else stored.settings.intent

    def project_questions() -> list[QuestionRecord]:
        return [q for q in questions.list_all() if q.project == project]

    def inputs(sprint: int) -> GoalInputs:
        from minions.direction.store import in_use
        from minions.dossiers.accepted import accepted_dossier, summary_lines

        direction = _part(lambda: in_use(directions.history(tenant_id, project)), None)
        accepted = _part(lambda: accepted_dossier(dossiers, project), None)
        return GoalInputs(
            project=project,
            sprint=sprint,
            milestone=milestone_line(direction, sprint),
            dossier=summary_lines(accepted.markdown) if accepted is not None else [],
            audit=_part(lambda: audit_line(audits.latest(tenant_id, project)), None),
            merges=_part(lambda: merge_lines(runs.list_by_project(project), tenant_id), []),
        )

    return GoalDeps(
        intent=intent,
        sprints=lambda: sprint_rows(decisions(), project),
        questions=project_questions,
        save_question=questions.save,
        inputs=inputs,
        call=call,
        record_turns=record_turns,
        cadence=timedelta(hours=manifest.planning_cadence_hours),
        recorder=_recorder(manifest),
    )


def _recorder(manifest: Manifest) -> str:
    from minions.models.roles import Role
    from minions.team.seats import acting_role

    return acting_role(manifest.crew_team, Role.MANAGER).value
