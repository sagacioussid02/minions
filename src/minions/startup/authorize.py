"""One action-aware authorization (beta-startup-lifecycle S-2).

Every path that creates or executes work asks :func:`authorize` with the
action it is about to take and the context it acts under. The answer is
one of three:

- ``Legacy``: the project is recorded as legacy; run exactly as before.
- ``Allow``: an enrolled project may take this action in its current phase.
- ``Hold``: it may not, with a reason a person can read.

The function is pure: the caller reads the stored facts
(:class:`StartupFacts`) and passes them in. A missing marker, a missing
current generation, a missing record or a failed read is always Hold,
never Legacy. A payload label or a job kind is never trusted on its own:
Alpha-owned work must carry an Alpha order receipt for the current
generation and Alpha operation.

This module only decides. Wiring it into the scheduler and the job
handlers is a separate change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from minions.startup.model import StartupRecord

Action = Literal[
    # Discovery and publication (Beta's own work).
    "dossier_analysis",
    "dossier_targeted_reread",
    "dossier_publication",
    # Always-on safety observation: site sentry, incidents, merge watch,
    # reading PR review state.
    "safety_observation",
    "merge_observation",
    # What an observer would start to fix what it saw.
    "remediation",
    # Ordinary cadence work.
    "weekly_planning",
    "scrum",
    "goal_meeting",
    "direction",
    "initiative",
    "judgment_dispatch",
    "war_room_replan",
    "decision_filing",
    "execute_approved",
    "merge_mutation",
    # Alpha-owned work (#721 A3, A4).
    "alpha_direction",
    "alpha_goal_meeting",
    "alpha_planning",
    "alpha_order_dispatch",
    "alpha_review",
    "alpha_merge",
    "alpha_verification",
    "alpha_close",
    # Drafting Sprint 0 for the owner after an owner-held or partial Alpha.
    "sprint_zero_draft",
]

CADENCE: frozenset[str] = frozenset(
    {
        "weekly_planning",
        "scrum",
        "goal_meeting",
        "direction",
        "initiative",
        "judgment_dispatch",
        "war_room_replan",
        "decision_filing",
    }
)
ALWAYS_OBSERVE: frozenset[str] = frozenset({"safety_observation", "merge_observation"})
ALPHA_OPERATION_BOUND: frozenset[str] = frozenset({"alpha_direction", "alpha_goal_meeting"})
ALPHA_ORDER_BOUND: frozenset[str] = frozenset(
    {
        "alpha_planning",
        "alpha_order_dispatch",
        "alpha_review",
        "alpha_merge",
        "alpha_verification",
        "alpha_close",
    }
)
ALPHA_ONLY: frozenset[str] = ALPHA_OPERATION_BOUND | ALPHA_ORDER_BOUND

AlphaDisposition = Literal["proved", "owner_held", "partial", "blocked"]


@dataclass(frozen=True)
class Allow:
    reason: str = ""

    kind: Literal["allow"] = "allow"


@dataclass(frozen=True)
class Hold:
    reason: str

    kind: Literal["hold"] = "hold"


@dataclass(frozen=True)
class Legacy:
    kind: Literal["legacy"] = "legacy"


Answer = Allow | Hold | Legacy


@dataclass(frozen=True)
class AlphaOrderReceipt:
    """The receipt Alpha-owned work acts under."""

    generation: int
    operation_id: str
    order_id: str
    # Written by the fake consumer used before #721's real Alpha exists.
    fake: bool = False


@dataclass(frozen=True)
class AuthContext:
    """What the caller says it acts under. Checked, never trusted alone."""

    generation: int | None = None
    phase: str | None = None
    operation_id: str | None = None
    alpha_receipt: AlphaOrderReceipt | None = None
    # A publication runs only under its own authorized publish intent (S-3).
    publish_intent: bool = False
    labels: dict[str, Any] = field(default_factory=dict)  # recorded, never read


@dataclass(frozen=True)
class StartupFacts:
    """What the store says about the project, read by the caller."""

    startup_mode: str | None
    current_generation: int | None
    record: StartupRecord | None
    read_failed: bool = False
    # The current generation's Alpha operation id, once Alpha opened.
    alpha_operation_id: str | None = None
    # How Alpha closed for the current generation, once it has.
    alpha_close: AlphaDisposition | None = None
    # Test enrollment accepts a fake consumer's receipts; real enrollment never.
    test_enrollment: bool = False


def authorize(action: Action, ctx: AuthContext, facts: StartupFacts) -> Answer:
    """Whether ``action`` may run for this project now. Never raises."""
    if facts.read_failed:
        return Hold("the project's startup state could not be read")
    mode = facts.startup_mode
    if mode == "legacy":
        if action in ALPHA_ONLY:
            return Hold("Alpha work does not apply to a legacy project")
        return Legacy()
    if mode != "beta":
        return Hold("the project has no startup marker")
    if facts.current_generation is None:
        return Hold("the project has no current generation")
    if ctx.generation is None:
        return Hold("the work names no generation")
    if ctx.generation != facts.current_generation:
        return Hold(
            f"the work is for generation {ctx.generation}, "
            f"but the current generation is {facts.current_generation}"
        )
    rec = facts.record
    if rec is None:
        return Hold("the current generation has no startup record")
    if rec.generation != facts.current_generation or rec.status == "superseded":
        return Hold("the startup record is not the current generation's")
    if ctx.phase is not None and ctx.phase != rec.phase:
        return Hold(f"the work is for the {ctx.phase} phase, but the project is in {rec.phase}")

    if action in ALWAYS_OBSERVE:
        return Allow("observation always runs")

    if rec.phase == "beta":
        return _beta(action, ctx, rec)
    if rec.phase == "alpha":
        return _alpha(action, ctx, facts)
    return _done(action)


def _beta(action: Action, ctx: AuthContext, rec: StartupRecord) -> Answer:
    if action == "dossier_analysis":
        if rec.status in ("queued", "running"):
            return Allow("Beta discovery")
        return Hold(f"Beta discovery is {rec.status}")
    if action == "dossier_publication":
        if ctx.publish_intent:
            return Allow("publication under its own intent")
        return Hold("publication runs only under its own authorized intent")
    if action == "remediation":
        return Hold("remediation waits until the startup phases finish")
    if action in CADENCE or action in ("execute_approved", "merge_mutation"):
        return Hold(f"{_say(action)} waits until Beta and Alpha finish")
    return Hold(f"{_say(action)} does not run during Beta")


def _receipt_ok(ctx: AuthContext, facts: StartupFacts) -> str | None:
    """None when the Alpha order receipt is valid, else why it is not."""
    r = ctx.alpha_receipt
    if r is None:
        return "Alpha work needs an Alpha order receipt"
    if r.generation != facts.current_generation:
        return "the Alpha order receipt is for another generation"
    if facts.alpha_operation_id is None or r.operation_id != facts.alpha_operation_id:
        return "the Alpha order receipt is not for the current Alpha operation"
    if r.fake and not facts.test_enrollment:
        return "a test consumer's receipt is not accepted in real enrollment"
    return None


def _alpha(action: Action, ctx: AuthContext, facts: StartupFacts) -> Answer:
    if action == "dossier_targeted_reread":
        return Allow("targeted re-read during Alpha")
    if action == "dossier_publication":
        if ctx.publish_intent:
            return Allow("publication under its own intent")
        return Hold("publication runs only under its own authorized intent")
    if action in ALPHA_OPERATION_BOUND:
        if facts.alpha_operation_id is not None and ctx.operation_id == facts.alpha_operation_id:
            return Allow("bound to the Alpha operation")
        return Hold("Alpha discussion must run under the current Alpha operation")
    if action in ALPHA_ORDER_BOUND or action in (
        "remediation",
        "merge_mutation",
        "execute_approved",
    ):
        why = _receipt_ok(ctx, facts)
        if why is None:
            return Allow("bound to an Alpha order receipt")
        if action == "execute_approved":
            return Hold("an ordinary approval is not executed while the project is in Alpha")
        return Hold(why)
    if action == "sprint_zero_draft":
        if facts.alpha_close in ("owner_held", "partial"):
            return Allow("Sprint 0 may be drafted for the owner; nothing is dispatched")
        return Hold("Sprint 0 waits for Alpha to close")
    if action in CADENCE:
        return Hold(f"{_say(action)} waits until Alpha finishes")
    return Hold(f"{_say(action)} does not run during Alpha")


def _done(action: Action) -> Answer:
    if action in ALPHA_ONLY:
        return Hold("Alpha has closed for this generation")
    if action == "dossier_analysis":
        return Allow("as today")
    return Allow("the startup phases are done")


def load_startup_facts(cur: Any, tenant_id: str, project_id: str) -> StartupFacts:
    """Read the facts :func:`authorize` needs, through ``cur``. Never raises:
    a failed read returns facts that hold every action."""
    from minions.startup.store_postgres import _REC_COLS, _record

    try:
        cur.execute(
            "SELECT startup_mode, current_generation FROM tenant_projects "
            "WHERE tenant_id = %s AND project_id = %s",
            (tenant_id, project_id),
        )
        row = cur.fetchone()
        if row is None:
            return StartupFacts(startup_mode=None, current_generation=None, record=None)
        mode, gen = row[0], row[1]
        if mode != "beta":
            return StartupFacts(startup_mode=mode, current_generation=gen, record=None)
        cur.execute(
            f"SELECT {_REC_COLS} FROM project_startup "
            "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
            (tenant_id, project_id, gen),
        )
        r = cur.fetchone()
        cur.execute(
            "SELECT id FROM startup_operations WHERE tenant_id = %s AND project_id = %s "
            "AND generation = %s AND phase = 'alpha'",
            (tenant_id, project_id, gen),
        )
        alpha = cur.fetchone()
        return StartupFacts(
            startup_mode=mode,
            current_generation=gen,
            record=_record(r) if r is not None else None,
            alpha_operation_id=str(alpha[0]) if alpha is not None else None,
        )
    except Exception:  # noqa: BLE001 - a failed read holds, never reads as legacy
        return StartupFacts(
            startup_mode=None, current_generation=None, record=None, read_failed=True
        )


def _say(action: str) -> str:
    return action.replace("_", " ").capitalize()


__all__ = [
    "ALPHA_ONLY",
    "CADENCE",
    "Action",
    "AlphaOrderReceipt",
    "Allow",
    "Answer",
    "AuthContext",
    "Hold",
    "Legacy",
    "StartupFacts",
    "authorize",
    "load_startup_facts",
]
