"""``may()``: what the crew may do on a project without its owner (design D3).

Pure: the caller loads the settings through the store factory and passes the
facts in, so every row of the design table is tested without a database. It
never loosens a gate: a merge it allows must still pass ``gates.evaluate``.

A missing settings record is read as the strictest settings (``owner_only``,
``owner_approves``). Nothing is ever allowed because a record is absent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from minions.autonomy.risk import RISK_ORDER
from minions.initiative.policy import BASELINE_NEVER_CLASSES
from minions.settings.model import ProjectSettings, consent_state
from minions.settings.wording import RISK, merge_scope

Action = Literal["merge_pr", "run_sprint_plan", "file_issue", "approve_direction"]
Needs = Literal["owner", "none"]

# The crew merge options and the highest risk each allows. High is never here.
_CREW_MAX: dict[str, str] = {"crew_low": "low", "crew_low_medium": "medium"}


@dataclass(frozen=True)
class ActionContext:
    """The facts an action is judged on. Each action reads only its own."""

    # merge_pr: the planner's risk raised by the risk floor (gates.evaluate's
    # effective risk). Unknown is treated as high.
    effective_risk: str | None = None
    # run_sprint_plan
    plan_has_features: bool | None = None
    within_budget: bool | None = None
    # file_issue
    issue_class: str | None = None
    issue_risk: str | None = None
    now: datetime = field(default_factory=lambda: datetime.now(tz=UTC))


@dataclass(frozen=True)
class Permit:
    allowed: bool
    reason: str
    setting: str  # the settings path that decided it
    needs: Needs  # who must act before it happens

    @property
    def summary(self) -> str:
        return self.reason


def _owner(reason: str, setting: str) -> Permit:
    return Permit(False, reason, setting, "owner")


def _ok(reason: str, setting: str) -> Permit:
    return Permit(True, reason, setting, "none")


def may(settings: ProjectSettings | None, action: Action, ctx: ActionContext) -> Permit:
    s = settings or ProjectSettings()
    missing = " (settings not set up yet)" if settings is None else ""
    p = s.permissions

    if action == "approve_direction":
        return _owner("The project direction is always yours to approve", "permissions.direction")

    if action == "merge_pr":
        risk = (ctx.effective_risk or "high").lower()
        if risk not in RISK_ORDER:
            risk = "high"
        if risk == "high":
            return _owner("High-risk pull requests always come to you", "permissions.merge")
        if p.merge == "owner_only":
            return _owner(f"Merges: you merge every pull request{missing}", "permissions.merge")
        state = consent_state(p.consent, ctx.now)
        if state != "active":
            why = {
                "none": "consent was never given",
                "expired": "consent ran out; renew it to let the crew merge",
                "paused": "you paused crew merges",
            }[state]
            return _owner(f"Merges come to you: {why}", "permissions.consent")
        cap = _CREW_MAX[p.merge]
        if RISK_ORDER[risk] > RISK_ORDER[cap]:
            return _owner(
                f"Merges: {merge_scope(p.merge)}; this pull request is {RISK[risk]}",
                "permissions.merge",
            )
        return _ok(
            f"Merges: {merge_scope(p.merge)}; this pull request is {RISK[risk]}",
            "permissions.merge",
        )

    if action == "run_sprint_plan":
        if p.sprint_plans == "owner_approves":
            return _owner(f"You approve every sprint plan{missing}", "permissions.sprint_plans")
        if ctx.plan_has_features is not False:
            return _owner(
                "The plan has feature work, which you approve", "permissions.sprint_plans"
            )
        if ctx.within_budget is not True:
            return _owner(
                "The plan may go over budget, so it comes to you", "permissions.sprint_plans"
            )
        return _ok("Within policy: no feature work and within budget", "permissions.sprint_plans")

    if action == "file_issue":
        cls = (ctx.issue_class or "").strip()
        risk = (ctx.issue_risk or "high").lower()
        if not cls:
            return _owner("Issues without a class come to you", "permissions.issues")
        never = {*BASELINE_NEVER_CLASSES, *(r.cls for r in p.issues.never_auto_approve)}
        if cls in never:
            return _owner(
                f"{cls} issues always come to you", "permissions.issues.never_auto_approve"
            )
        for rule in p.issues.auto_approve:
            if rule.cls == cls and RISK_ORDER.get(risk, 2) <= RISK_ORDER[rule.max_risk]:
                return _ok(
                    f"{cls} issues up to {RISK[rule.max_risk]} are filed ready",
                    "permissions.issues.auto_approve",
                )
        return _owner(
            f"No rule files {cls} issues ({RISK.get(risk, risk)}) on its own", "permissions.issues"
        )

    raise ValueError(f"unknown action: {action}")  # pragma: no cover
