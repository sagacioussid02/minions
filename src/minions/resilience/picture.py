"""The shared project picture (team-resilience D1).

A read model: every fact carries its scope and how it was read. Missing,
partial, truncated, unreadable, inaccessible or unconfigured facts are
kept as such and are never read as passing, zero or "no work".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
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
    run_id: str = ""  # the pinned check run / workflow run receipt; "" = not pinned
    attempt: int = 0  # the run's attempt number; 0 = not known

    @property
    def pinned(self) -> bool:
        return bool(self.run_id.strip()) and bool(self.sha.strip())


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
    # How this PR's checks were read, and its own base's required checks as
    # (workflow, name); None = not known. Never borrowed from the default
    # branch or another repository.
    checks_read: ReadOutcome = ReadOutcome.NOT_CONFIGURED
    required_checks: tuple[tuple[str, str], ...] | None = None
    base_ref: str = ""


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
    head_sha: str = ""  # provenance only, never part of the failure identity
    run_id: str = ""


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
    # How the delivery-state facts below were read. Until a loader reads them
    # completely they prove nothing: defaults are not evidence of no work.
    delivery_read: ReadOutcome = ReadOutcome.NOT_CONFIGURED
    # Required checks on the default branch as (workflow, name); None = not
    # known, so no "passing" claim can be made.
    required_checks: tuple[tuple[str, str], ...] | None = None
    claims: tuple[ClaimFact, ...] = ()
    owner_inputs: tuple[OwnerInput, ...] = ()
    last_crew_merge_at: datetime | None = None
    onboarded_at: datetime | None = None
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

    def fresh(self, now: datetime, max_age: timedelta) -> bool:
        """Read at or before ``now`` and no older than ``max_age``."""
        return timedelta(0) <= now - self.read_at <= max_age

    def head_failure(self, workflow: str, name: str) -> CheckFact | None:
        """The current attempt of a pinned check at the exact default head,
        when that attempt failed. A rerun that passed, or an ambiguous
        current attempt, is not a failure."""
        if self.head_checks_read is not ReadOutcome.COMPLETE or not self.head_sha:
            return None
        cur = current_checks(self.head_checks, self.head_sha).get((workflow, name))
        return cur if cur is not None and cur.conclusion == "failure" else None


AMBIGUOUS = "ambiguous"


def current_checks(checks: tuple[CheckFact, ...], head: str) -> dict[tuple[str, str], CheckFact]:
    """The current attempt per (workflow, name) among pinned checks at
    ``head``. Attempt numbers order attempts of one run only: runs with
    different ids have no verified order, so more than one run is
    ``ambiguous``. Within the run, the single highest known attempt wins;
    an unknown attempt number, a tie, or one run and attempt recorded with
    two different conclusions is ``ambiguous`` too."""
    groups: dict[tuple[str, str], list[CheckFact]] = {}
    for c in checks:
        if c.pinned and c.sha == head:
            groups.setdefault((c.workflow, c.name), []).append(c)
    out: dict[tuple[str, str], CheckFact] = {}
    for key, cs in groups.items():
        first = cs[0]
        amb = CheckFact(first.sha, first.workflow, first.name, AMBIGUOUS, None, first.run_id)
        if len({c.run_id for c in cs}) != 1:
            out[key] = amb
            continue
        by_attempt: dict[int, set[tuple[str, object]]] = {}
        for c in cs:
            by_attempt.setdefault(c.attempt, set()).add((c.conclusion, c.failure))
        if any(len(v) > 1 for v in by_attempt.values()):
            out[key] = amb
            continue
        attempts = sorted(by_attempt)
        if len(attempts) == 1:
            out[key] = next(c for c in cs if c.attempt == attempts[0])
        elif attempts[0] <= 0:
            out[key] = amb  # an attempt with no number cannot be ordered
        else:
            out[key] = next(c for c in cs if c.attempt == attempts[-1])
    return out
