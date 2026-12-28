"""The Alpha hand-off contract (beta-startup-lifecycle S-3, task 6).

Beta hands Alpha one :class:`Handoff` per generation, written from the
committed Beta outcome's ``alpha.v1`` intent. The consumer acknowledges it
by writing its receipt (receipt, not completion) and later closes it with
one disposition: ``proved``, ``owner_held``, ``partial`` or ``blocked``.

Rules every store enforces (:func:`check_ack`, :func:`check_close`):

- a fake consumer's receipts are accepted only in test enrollment;
- only the consumer that acknowledged may close, and only after it did;
- a close counts only for the project's **current** generation;
- a close is final: the same close again is a no-op, a different one is
  refused;
- a hand-off that could not be delivered is ``blocked`` with its reason and
  is never read as readiness (:func:`alpha_close_for` returns None for it).

The payload carries the owner's goals and settings revisions as evidence,
not permission: permissions, consent and cost limits are re-read live at
each action.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from minions.startup.authorize import AlphaDisposition
from minions.startup.model import Outcome
from minions.startup.transitions import ALPHA_INTENT_TYPE

HandoffMode = Literal["full", "verify_gaps", "direction_readonly"]
HandoffStatus = Literal["pending", "acknowledged", "closed", "blocked"]
Consumer = Literal["alpha", "fake"]

_NS = uuid.UUID("7d1d3a4e-2a0f-4f5e-9a51-5b6c0e2f8a11")


class HandoffRefused(ValueError):  # noqa: N818 - a refusal, not a crash
    """The store refused an acknowledgement, close or block."""


def handoff_id(tenant_id: object, project_id: object, generation: int, type_: str) -> str:
    """One id per (tenant, project, generation, type), the same from every caller."""
    t, p = uuid.UUID(str(tenant_id)), uuid.UUID(str(project_id))
    return str(uuid.uuid5(_NS, f"{t}:{p}:{generation}:{type_}"))


def _uuid_text(v: Any) -> str:
    return str(uuid.UUID(str(v)))


class Handoff(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    generation: int = Field(ge=1)
    type: Literal["alpha.v1"] = "alpha.v1"
    version: int = Field(default=1, ge=1)
    mode: HandoffMode
    baseline_ref: str | None = None
    repo_sha: str
    verified_domains: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    owner_revision: str | None = None
    settings_revision: str | None = None
    correlation_id: str
    status: HandoffStatus = "pending"
    consumer: Consumer | None = None
    ack_receipt: dict[str, Any] | None = None
    acknowledged_at: datetime | None = None
    disposition: AlphaDisposition | None = None
    close_receipt: dict[str, Any] | None = None
    closed_at: datetime | None = None
    blocked_reason: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    _norm = field_validator("tenant_id", "project_id", "correlation_id", mode="before")(_uuid_text)


def handoff_from_outcome(
    *,
    tenant_id: str,
    project_id: str,
    generation: int,
    outcome: Outcome,
    verified_domains: list[str],
    owner_revision: str | None,
    settings_revision: str | None,
    correlation_id: str | None = None,
) -> Handoff:
    """The hand-off a committed Beta outcome's ``alpha.v1`` intent describes."""
    intent = outcome.successor_receipt or {}
    if intent.get("type") != ALPHA_INTENT_TYPE:
        raise HandoffRefused("the outcome carries no Alpha intent")
    if outcome.status not in ("verified", "partial"):
        raise HandoffRefused(f"a {outcome.status} outcome hands nothing to Alpha")
    if not outcome.repo_sha:
        raise HandoffRefused("a hand-off names the commit, or 'empty' for an empty repository")
    mode = intent.get("mode")
    if mode not in ("full", "verify_gaps", "direction_readonly"):
        raise HandoffRefused(f"unknown Alpha intent mode: {mode!r}")
    return Handoff(
        id=handoff_id(tenant_id, project_id, generation, ALPHA_INTENT_TYPE),
        tenant_id=tenant_id,
        project_id=project_id,
        generation=generation,
        mode=mode,
        baseline_ref=outcome.baseline_ref,
        repo_sha=outcome.repo_sha,
        verified_domains=sorted(set(verified_domains)),
        gaps=[str(g) for g in intent.get("gaps", [])],
        owner_revision=owner_revision,
        settings_revision=settings_revision,
        correlation_id=correlation_id or str(uuid.uuid4()),
    )


def check_ack(h: Handoff, consumer: Consumer, *, test_enrollment: bool) -> bool:
    """True to write the acknowledgement, False when it is already written.
    Raises :class:`HandoffRefused` otherwise."""
    if consumer == "fake" and not test_enrollment:
        raise HandoffRefused("a test consumer's receipt is not accepted in real enrollment")
    if h.status == "blocked":
        raise HandoffRefused(f"the hand-off is blocked: {h.blocked_reason}")
    if h.status == "pending":
        return True
    if h.consumer == consumer:
        return False
    raise HandoffRefused(f"the hand-off was already acknowledged by {h.consumer}")


def check_close(
    h: Handoff,
    consumer: Consumer,
    disposition: AlphaDisposition,
    receipt: dict[str, Any],
    *,
    current_generation: int | None,
    test_enrollment: bool,
) -> bool:
    """True to write the close, False when the same close is already written.
    Raises :class:`HandoffRefused` otherwise."""
    if consumer == "fake" and not test_enrollment:
        raise HandoffRefused("a test consumer's receipt is not accepted in real enrollment")
    if current_generation != h.generation:
        raise HandoffRefused("only a close for the current generation counts")
    if disposition == "blocked" and not str(receipt.get("reason") or "").strip():
        raise HandoffRefused("a blocked close says why and what would resume it")
    if h.status == "closed":
        if h.consumer == consumer and h.disposition == disposition:
            return False
        raise HandoffRefused("Alpha has already closed for this generation")
    if h.status != "acknowledged":
        raise HandoffRefused("Alpha closes only after it acknowledged the hand-off")
    if h.consumer != consumer:
        raise HandoffRefused(f"only {h.consumer}, which acknowledged it, may close it")
    return True


def check_block(h: Handoff, reason: str) -> None:
    if not reason.strip():
        raise HandoffRefused("a blocked hand-off says why")
    if h.status != "pending":
        raise HandoffRefused(f"only an undelivered hand-off can be blocked, not a {h.status} one")


def alpha_close_for(
    h: Handoff | None, *, current_generation: int | None, test_enrollment: bool
) -> AlphaDisposition | None:
    """How Alpha closed for the current generation, as authorization reads it.

    None while the hand-off is pending, acknowledged or blocked, for another
    generation, or closed by a fake consumer outside test enrollment."""
    if h is None or h.status != "closed" or h.generation != current_generation:
        return None
    if h.consumer == "fake" and not test_enrollment:
        return None
    return h.disposition


__all__ = [
    "Consumer",
    "Handoff",
    "HandoffMode",
    "HandoffRefused",
    "HandoffStatus",
    "alpha_close_for",
    "check_ack",
    "check_block",
    "check_close",
    "handoff_from_outcome",
    "handoff_id",
]
