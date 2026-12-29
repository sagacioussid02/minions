"""The startup gate in the scheduler and the worker (beta-startup-lifecycle S-2).

:func:`minions.startup.authorize.authorize` decides; this module asks it at
the two places work begins:

- **scheduling**: :func:`scheduling_hold` says whether the scheduler may
  materialize a kind of job for a project;
- **execution**: :func:`gate_handler` wraps a project-scoped job handler so
  a held job finishes without running, and :func:`filter_projects` drops
  held projects from a tenant-wide sweep (the execute sweep) by name.

A legacy project gets ``Legacy`` and runs exactly as before. An enrolled
project with a missing marker, record or generation, or a failed read, is
held with a visible reason.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import Any
from uuid import UUID

from minions.jobs.models import Job, JobKind
from minions.startup.authorize import (
    Action,
    AuthContext,
    Hold,
    StartupFacts,
    authorize,
    load_startup_facts,
)

logger = logging.getLogger(__name__)

Handler = Callable[[Job], str | None]

#: The action each project-scoped job kind performs. A kind not listed is
#: not gated here (tenant-wide sweeps are gated per project inside them).
JOB_ACTIONS: dict[JobKind, Action] = {
    JobKind.WEEKLY_PLANNING: "weekly_planning",
    JobKind.SCRUM: "scrum",
    JobKind.INITIATIVE: "initiative",
    JobKind.PO_JUDGMENT: "judgment_dispatch",
    JobKind.WAR_ROOM_REPLAN: "war_room_replan",
    JobKind.SITE_SENTRY: "safety_observation",
    JobKind.DOSSIER_ANALYSIS: "dossier_analysis",
}

HELD_PREFIX = "held by startup: "

#: How long a job waits before it asks again when the project's startup state
#: could not be read where it executes.
UNREADABLE_RETRY = timedelta(minutes=5)


def ordinary_context(facts: StartupFacts) -> AuthContext:
    """Ordinary work acts on the project's current generation."""
    return AuthContext(generation=facts.current_generation)


def hold_reason(action: Action, facts: StartupFacts) -> str | None:
    """None when ``action`` may run (Allow or Legacy), else why it is held."""
    answer = authorize(action, ordinary_context(facts), facts)
    return answer.reason if isinstance(answer, Hold) else None


def scheduling_hold(action: Action, facts: StartupFacts | None) -> str | None:
    """The scheduler's check. ``facts`` is None when the caller did not read
    startup state at all (callers that predate the gate), which keeps that
    caller's behaviour unchanged; the production loader always reads it."""
    if facts is None:
        return None
    return hold_reason(action, facts)


def read_facts(tenant_id: UUID | str, project: str) -> StartupFacts:
    """Read one project's startup facts by its tenant_projects name. Never raises."""
    try:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT project_id FROM tenant_projects WHERE tenant_id = %s AND project = %s",
                (str(tenant_id), project),
            )
            row = cur.fetchone()
            if row is None:
                return StartupFacts(startup_mode=None, current_generation=None, record=None)
            return load_startup_facts(cur, str(tenant_id), str(row[0]))
    except Exception:  # noqa: BLE001 - a failed read holds, never reads as legacy
        logger.warning("startup facts for %s unreadable", project, exc_info=True)
        return StartupFacts(
            startup_mode=None, current_generation=None, record=None, read_failed=True
        )


def gate_handler(
    kind: JobKind,
    handler: Handler,
    facts_for: Callable[[UUID, str], StartupFacts] = read_facts,
) -> Handler:
    """Wrap ``handler`` so a held job finishes without running.

    A failed read is not a hold the job can finish on: finishing would count
    as the occurrence having run and push the next one a whole cadence out,
    so a passing database blip would strand a legacy project's planning or
    scrum. The job is deferred instead and asks again shortly; nothing runs
    until the state reads."""
    action = JOB_ACTIONS.get(kind)
    if action is None:
        return handler

    def gated(job: Job) -> str | None:
        if job.project is None:
            return handler(job)
        facts = facts_for(job.tenant_id, job.project)
        if facts.read_failed:
            from minions.scheduled.worker import JobDeferredError

            raise JobDeferredError(
                "the project's startup state could not be read", delay=UNREADABLE_RETRY
            )
        reason = hold_reason(action, facts)
        if reason is not None:
            return HELD_PREFIX + reason
        return handler(job)

    return gated


def filter_projects(
    tenant_id: UUID,
    projects: Iterable[str],
    action: Action,
    facts_for: Callable[[UUID, str], StartupFacts] = read_facts,
    held: list[tuple[str, str]] | None = None,
) -> list[str]:
    """The projects a tenant-wide sweep may act on; held ones skipped by name.

    A sibling's hold never affects the others. ``held`` collects
    ``(project, reason)`` for the caller to log."""
    out: list[str] = []
    for p in projects:
        reason = hold_reason(action, facts_for(tenant_id, p))
        if reason is None:
            out.append(p)
        else:
            logger.info("startup gate: %s skipped for %s: %s", action, p, reason)
            if held is not None:
                held.append((p, reason))
    return out


def facts_by_project(
    cur: Any, rows: Iterable[tuple[Any, ...]]
) -> dict[tuple[Any, str], StartupFacts]:
    """Facts for the scheduler's projects from ``(tenant_id, project, project_id,
    startup_mode, current_generation)`` rows. Only an enrolled project costs
    further reads; a legacy one is answered from its row."""
    out: dict[tuple[Any, str], StartupFacts] = {}
    for tenant_id, project, project_id, mode, generation in rows:
        if mode == "legacy":
            out[(tenant_id, project)] = StartupFacts(
                startup_mode="legacy", current_generation=generation, record=None
            )
        else:
            out[(tenant_id, project)] = load_startup_facts(cur, str(tenant_id), str(project_id))
    return out


__all__ = [
    "HELD_PREFIX",
    "JOB_ACTIONS",
    "UNREADABLE_RETRY",
    "facts_by_project",
    "filter_projects",
    "gate_handler",
    "hold_reason",
    "read_facts",
    "scheduling_hold",
]
