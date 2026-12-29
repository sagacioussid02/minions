"""Beta outcomes and resumption: the one transition table (S-3).

:func:`beta_transition` maps what a Beta attempt found to what happens next.
Every row is listed; none falls through to planning. :func:`may_reopen`
says which trigger may reopen a stopped operation. Both are pure.

The caller commits the returned :class:`~minions.startup.model.Outcome`
through the store's ``finish`` with its live attempt token. A ``retry``
row commits nothing: the job retries within its own attempt limits.
A ``nothing`` row (dry run, stale token, superseded generation) changes no
record, promotes nothing, publishes nothing and hands nothing off.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from minions.startup.model import BlockKind, Outcome, StartupRecord

BetaResultKind = Literal[
    "verified",
    "partial",
    "empty_repository",
    "machinery_error",
    "budget_exhausted",
    "token_unavailable",
    "grant_revoked",
    "repo_not_in_installation",
    "identity_mismatch",
    "grounding_failure",
    "dry_run",
    "stale_token",
    "superseded",
]

Trigger = Literal[
    "grant_restored",
    "headroom_raised",
    "token_available",
    "operator_retry",
    "owner_retry",
    "reconcile",
]

ALPHA_INTENT_TYPE = "alpha.v1"


@dataclass(frozen=True)
class BetaResult:
    kind: BetaResultKind
    reason: str = ""
    baseline_ref: str | None = None
    repo_sha: str | None = None
    # partial: the read-only gaps Alpha should verify, and whether the
    # repository identity and SHA can be trusted at all.
    gaps: tuple[str, ...] = ()
    identity_trusted: bool = True
    # machinery_error / token_unavailable: whether the job has tries left.
    attempts_left: bool = False


@dataclass(frozen=True)
class Transition:
    """What to do with one Beta result."""

    action: Literal["commit", "retry", "nothing"]
    outcome: Outcome | None = None
    note: str = ""


def _alpha_intent(mode: str, **extra: Any) -> dict[str, Any]:
    return {"type": ALPHA_INTENT_TYPE, "mode": mode, **extra}


def _blocked(kind: BlockKind, reason: str) -> Transition:
    return Transition("commit", Outcome(status="blocked", block_kind=kind, reason=reason))


def beta_transition(result: BetaResult) -> Transition:
    """The one exhaustive transition table for a Beta attempt."""
    k = result.kind
    if k == "verified":
        return Transition(
            "commit",
            Outcome(
                status="verified",
                baseline_ref=result.baseline_ref,
                repo_sha=result.repo_sha,
                successor_receipt=_alpha_intent("full"),
            ),
        )
    if k == "partial":
        if not result.identity_trusted:
            # A partial result whose repository identity or SHA cannot be
            # trusted is not a baseline at all.
            return _blocked("grant", result.reason or "repository identity could not be confirmed")
        return Transition(
            "commit",
            Outcome(
                status="partial",
                reason=result.reason or None,
                baseline_ref=result.baseline_ref,
                repo_sha=result.repo_sha,
                successor_receipt=_alpha_intent("verify_gaps", gaps=list(result.gaps)),
            ),
        )
    if k == "empty_repository":
        return Transition(
            "commit",
            Outcome(
                status="verified",
                reason="the repository has no commits",
                baseline_ref=result.baseline_ref,
                repo_sha="empty",
                # A read-only direction discussion; no bootstrap write without
                # its own permission.
                successor_receipt=_alpha_intent("direction_readonly", bootstrap_write=False),
            ),
        )
    if k == "machinery_error":
        if result.attempts_left:
            return Transition("retry", note="the job retries within its limits")
        return _blocked("machinery", result.reason or "the analysis failed on every attempt")
    if k == "budget_exhausted":
        return _blocked("budget", result.reason or "the startup budget is used up")
    if k == "token_unavailable":
        if result.attempts_left:
            return Transition("retry", note="the token was unavailable; retrying with backoff")
        return _blocked("auth_transient", result.reason or "the installation token was unavailable")
    if k in ("grant_revoked", "repo_not_in_installation", "identity_mismatch"):
        return _blocked("grant", result.reason or k.replace("_", " "))
    if k == "grounding_failure":
        return Transition(
            "commit",
            Outcome(status="failed", reason=result.reason or "the draft failed verification"),
        )
    # dry_run, stale_token, superseded: nothing is recorded or promoted.
    return Transition("nothing", note=f"{k.replace('_', ' ')}: nothing promoted or handed off")


#: Which triggers may reopen which stop (S-3, "Resumption").
_REOPENS: dict[tuple[str, str | None], frozenset[str]] = {
    ("blocked", "grant"): frozenset({"grant_restored", "operator_retry"}),
    ("blocked", "budget"): frozenset({"headroom_raised", "operator_retry"}),
    ("blocked", "auth_transient"): frozenset({"token_available", "operator_retry"}),
    ("blocked", "machinery"): frozenset({"operator_retry", "reconcile"}),
    ("failed", None): frozenset({"owner_retry", "operator_retry"}),
}


def may_reopen(record: StartupRecord, trigger: Trigger) -> bool:
    """Whether ``trigger`` may reopen this generation's stopped operation.

    Only a stopped record (``blocked`` or ``failed``) reopens, and only on a
    trigger that answers its stop: a restored grant does not reopen a budget
    stop, and a failed verification resumes only on an explicit retry."""
    allowed = _REOPENS.get((record.status, record.block_kind))
    return allowed is not None and trigger in allowed


__all__ = [
    "ALPHA_INTENT_TYPE",
    "BetaResult",
    "BetaResultKind",
    "Transition",
    "Trigger",
    "beta_transition",
    "may_reopen",
]
