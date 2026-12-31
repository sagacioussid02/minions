"""Crew initiative: the records (openspec/changes/crew-initiative, issue #337).

The crew finds low-risk work on its own. A **signal** is evidence a sweep
collected without an LLM (a failing check, a lint error, a stale issue). A
**proposal** is what triage makes of the signals. An **item** is a proposal
that was filed, tracked from filing to its outcome so the crew answers for
what it started.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

# The autonomy tier (design §5). ``default_yes`` is shown as the GitHub label
# ``autonomy:default-yes``.
Tier = Literal["auto", "default_yes", "owner"]
TIERS: tuple[Tier, ...] = ("auto", "default_yes", "owner")

# Same kinds the work queue uses, plus bookkeeping (labels, stale issues,
# merged branches): it changes no product code.
WorkKind = Literal["feature", "bug", "tech_debt", "docs", "ops", "chore"]
Size = Literal["xs", "s", "m", "l", "xl"]

ItemState = Literal[
    "proposed",  # filed; waiting for the queue (or the owner)
    "started",  # the crew claimed it
    "pr_open",  # a draft PR is up
    "merged",  # the PR merged
    "closed_by_owner",  # the owner declined: closed the PR or issue, or rejected
    "reverted",  # the merge was reverted
    "dropped",  # triage or grounding dropped it before filing
    "deferred",  # held back by a cap
]
# An item in one of these states still holds its signature: the same signal
# is not proposed again while it is open.
OPEN_STATES: tuple[ItemState, ...] = ("proposed", "started", "pr_open")
# The crew is working on it: counts against ``max_in_flight``.
IN_FLIGHT_STATES: tuple[ItemState, ...] = ("started", "pr_open")
# Counts against the weekly and daily filing caps.
FILED_STATES: tuple[ItemState, ...] = (
    "proposed",
    "started",
    "pr_open",
    "merged",
    "closed_by_owner",
    "reverted",
)
OUTCOME_STATES: tuple[ItemState, ...] = ("merged", "closed_by_owner", "reverted")

EvidenceKind = Literal["path", "sample", "run", "pr", "issue", "url", "fact"]


class Evidence(BaseModel):
    """One checkable reference. ``id`` is what proposals cite."""

    id: str
    kind: EvidenceKind
    ref: str  # "src/app.ts:42", a sample id, a run id, "#12", a URL
    quote: str | None = None  # the text expected at ``ref``, when there is one


class Signal(BaseModel):
    """Evidence one collector found on one project. No LLM was involved."""

    source: str  # collector name: "health", "ci", "dependabot", ...
    project: str
    tenant_id: str
    signature: str
    title: str
    evidence: list[Evidence] = Field(default_factory=list)
    # How strongly the signal says something is wrong (design §5): 1.0 for a
    # failing check or red CI, 0.6 for a lint error or hot spot, 0.3 for a
    # TODO or a stale item.
    strength: float = Field(default=0.3, ge=0.0, le=1.0)
    facts: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class WorkProposal(BaseModel):
    """What a triaging role proposes from the signals."""

    kind: WorkKind
    size: Size
    title: str = Field(min_length=1, max_length=200)
    why_now: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    acceptance: str = ""
    delegate_to: str = ""  # a role in the project roster
    predicted_paths: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    proposer_role: str = "manager"
    source: str = ""  # the collector of the strongest cited signal
    signature: str = ""


class InitiativeItem(BaseModel):
    """A proposal the crew filed, and what came of it."""

    id: UUID = Field(default_factory=uuid4)
    tenant_id: str
    project: str
    signature: str
    source: str
    kind: WorkKind
    tier: Tier
    score: float = Field(default=0.0, ge=0.0, le=1.0)
    title: str
    proposer_role: str
    delegate_role: str | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    state: ItemState = "proposed"
    reason: str | None = None  # why dropped / deferred / declined
    decision_id: str | None = None
    issue_ref: str | None = None  # "owner/repo#12" in the issue queue
    pr_url: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    resolved_at: datetime | None = None


class InitiativePause(BaseModel):
    """Initiative stopped on one project until the owner resumes it (design §7)."""

    tenant_id: str
    project: str
    reason: str
    paused_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def signature_for(source: str, project: str, *parts: str) -> str:
    """A stable dedupe key for one signal: the same finding hashes the same.

    Parts are normalised (trimmed, lowercased) so cosmetic differences in the
    evidence don't make a repeat look new.
    """
    norm = "\x1f".join(p.strip().lower() for p in (source, project, *parts))
    return hashlib.sha256(norm.encode()).hexdigest()[:24]


class InitiativeError(ValueError):
    """An initiative record that can't be saved as asked."""
