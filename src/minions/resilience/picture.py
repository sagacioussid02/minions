"""The shared project picture (team-resilience D1).

A read model: every fact carries its scope and how it was read. Missing,
partial, truncated, unreadable, inaccessible or unconfigured facts are
kept as such and are never read as passing, zero or "no work".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from minions.resilience.identity import FailureId


class ReadOutcome(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    TRUNCATED = "truncated"
    UNREADABLE = "unreadable"
    NO_ACCESS = "no_access"
    NOT_CONFIGURED = "not_configured"

    @property
    def trustworthy(self) -> bool:
        return self is ReadOutcome.COMPLETE


@dataclass(frozen=True)
class Scope:
    """Stable scope. Slugs and PR numbers alone never identify a fact."""

    tenant_id: str
    project_id: str
    repo_id: str | None = None


@dataclass(frozen=True)
class CheckFact:
    """One pinned check at one SHA."""

    sha: str
    workflow: str
    name: str
    conclusion: str  # success | failure | pending | neutral | skipped | ...
    failure: FailureId | None = None


@dataclass(frozen=True)
class PrFact:
    number: int
    repo_id: str
    head_sha: str
    base_sha: str
    crew_authored: bool
    files: tuple[str, ...]
    checks: tuple[CheckFact, ...]
    order_id: str | None = None
    approved_by_crew: bool = False
    files_read: ReadOutcome = ReadOutcome.COMPLETE


@dataclass(frozen=True)
class Attempt:
    """One unique durable attempt (receipt), never an observation of one."""

    attempt_id: str
    item: str  # order / PR / question / plan id it belongs to
    repo_id: str | None
    source: str  # job | preflight | ci | fix_loop | gate | question | plan
    at: datetime
    outcome: str  # failed | succeeded | withdrawn | replaced | created
    failure: FailureId | None = None


@dataclass(frozen=True)
class ClaimFact:
    """A recorded claim to check against its artifact (said vs did)."""

    claim_id: str
    item: str
    kind: str  # pr_claims | sprint_close | count | escalation
    agrees: bool | None  # None = could not be checked
    detail: str = ""


@dataclass(frozen=True)
class OwnerInput:
    input_id: str
    item: str
    at: datetime
    kind: str  # answer | approval | grant
    matched_option: bool
    acted_on: bool
    window_hours: float = 1.0


@dataclass(frozen=True)
class ProjectPicture:
    scope: Scope
    read_at: datetime
    generation: str
    default_branch: str | None
    head_sha: str | None
    head_checks: tuple[CheckFact, ...]
    head_checks_read: ReadOutcome
    open_prs: tuple[PrFact, ...]
    prs_read: ReadOutcome
    attempts: tuple[Attempt, ...]
    attempts_read: ReadOutcome
    claims: tuple[ClaimFact, ...] = ()
    owner_inputs: tuple[OwnerInput, ...] = ()
    last_crew_merge_at: datetime | None = None
    onboarded_at: datetime | None = None
    has_crew_pr_ever: bool = True
    # Delivery state inputs for no_progress (D2).
    approved_deliverable_due: bool = False
    due_items: tuple[str, ...] = ()  # items of the due deliverable
    verified_delivery_in_window: bool = False
    proposal_awaiting_owner: bool = False
    owner_paused: bool = False
    read_only_onboarding: bool = False
    non_delivery_goal: bool = False
    budget_or_permission_stop: str | None = None
    runnable_work_verified_empty: bool = False
    knowledge_baseline_id: str | None = None
    knowledge_generation: str | None = None
    notes: tuple[str, ...] = field(default=())

    def head_failure(self, workflow: str, name: str) -> CheckFact | None:
        for c in self.head_checks:
            if c.workflow == workflow and c.name == name and c.conclusion == "failure":
                return c
        return None
