"""Crash reconciliation for GitHub writes (One Source of Truth PR 4, D4).

The D4 contract: workers are replaceable, and a retry after a crash must
never duplicate an external effect. The dangerous window is precise —
GitHub has *accepted* a write, but the worker died (or the response was
lost) before Minions recorded the outcome. Re-executing blind would
create a second PR; assuming failure would strand work that landed.

The rules, specified in advance (spec PR 4 task 6):

- **Every external operation carries a stable operation identity.** For
  a pull request that identity is its head branch: engineer branch
  names derive deterministically from the decision/task id
  (``branch_name_for_decision`` / ``branch_name_for_task``), and the
  commits on the branch carry ``Minions-Run-Id`` / ``Minions-Decision-Id``
  trailers as the secondary identity.
- **Recovery reconciles against GitHub, the origin for PR facts.** Before
  creating, look the branch up. A PR that already exists — open, or
  already merged — is *adopted*: recorded as this operation's outcome,
  never re-created.
- **An outcome that cannot be proved is held for a human**, with its
  evidence, and is never retried blind: an ambiguous create (transport
  failure, 5xx, a 422 race) whose re-lookup cannot prove what happened
  raises :class:`AmbiguousOutcomeError`; so does a PR found closed
  without merging — someone or something already decided about it, and
  re-creating would fight that decision.
- **Merges stay at their existing call sites** (the repo convention:
  the set of modules calling ``merge_pull_request`` does not grow).
  This module only *reads* merge state: :func:`adopted_merge` lets a
  caller whose merge response was lost learn, from GitHub itself,
  whether the merge in fact landed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from minions.github.client import GitHubClient, GitHubError
from minions.github.models import PullRequest

logger = logging.getLogger(__name__)


class AmbiguousOutcomeError(RuntimeError):
    """A GitHub write's outcome cannot be proved from GitHub.

    Carries the evidence a human needs to adjudicate. Callers must
    surface it (a held job, an owner handoff, a skip reason) — never
    retry the write blind in the same operation.
    """

    def __init__(self, message: str, *, evidence: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.evidence: dict[str, Any] = evidence or {}


@dataclass(frozen=True)
class ReconciledPullRequest:
    """The PR an operation ended up with, and how it got it."""

    pr: PullRequest
    adopted: bool  # True: the PR already existed; this call created nothing.
    evidence: dict[str, Any] = field(default_factory=dict)


def _is_ambiguous(error: GitHubError) -> bool:
    """True when the error leaves the write's outcome unknown.

    No status (transport failure — the response may have been lost after
    GitHub accepted the write), a server error (5xx), or 422 (GitHub's
    "already exists" for a duplicate PR create) are ambiguous. Other
    4xx are definitive refusals: the write did not happen.
    """
    return error.status_code is None or error.status_code >= 500 or error.status_code == 422


def _lookup(github: GitHubClient, *, head: str, operation: str) -> PullRequest | None:
    """The PR for ``head``, or raise AmbiguousOutcomeError if unreadable."""
    try:
        return github.find_pull_request_for_branch(branch=head)
    except GitHubError as e:
        raise AmbiguousOutcomeError(
            f"{operation}: cannot read GitHub state for branch {head!r} "
            f"({e}); holding for a human rather than writing blind",
            evidence={"operation": operation, "head": head, "lookup_error": str(e)[:300]},
        ) from e


def _adopt_or_hold(
    pr: PullRequest, *, head: str, operation: str, via: str
) -> ReconciledPullRequest:
    """An existing PR is the operation's outcome — unless it was closed
    unmerged, which is a decision a human (or policy) already made."""
    if pr.merged or pr.state == "open":
        logger.info(
            "github_reconcile adopted pr=%s head=%s via=%s operation=%s",
            pr.number,
            head,
            via,
            operation,
        )
        return ReconciledPullRequest(
            pr=pr, adopted=True, evidence={"via": via, "state": pr.state, "merged": pr.merged}
        )
    raise AmbiguousOutcomeError(
        f"{operation}: PR #{pr.number} for branch {head!r} is closed without "
        "merging; a human or policy already decided about it — holding "
        "instead of re-creating",
        evidence={
            "operation": operation,
            "head": head,
            "pr_number": pr.number,
            "state": pr.state,
            "merged": pr.merged,
        },
    )


def adopt_existing_pull_request(
    github: GitHubClient, *, head: str, operation: str
) -> ReconciledPullRequest | None:
    """The PR GitHub already has for ``head``, adopted — or None.

    Lookup only; creates nothing. Raises :class:`AmbiguousOutcomeError`
    when GitHub's state cannot be read, or when the branch's PR is
    closed without merging (a decision already made about it).
    """
    existing = _lookup(github, head=head, operation=operation)
    if existing is None:
        return None
    return _adopt_or_hold(existing, head=head, operation=operation, via="lookup")


def ensure_pull_request(
    github: GitHubClient,
    *,
    head: str,
    base: str,
    title: str,
    body: str,
    draft: bool,
    operation: str,
) -> ReconciledPullRequest:
    """Open the PR for ``head``, or adopt the one GitHub already has.

    ``head`` is the operation identity (see the module docstring): the
    same operation always names the same branch, so "does a PR exist
    for this branch?" is a complete reconciliation question.
    """
    existing = adopt_existing_pull_request(github, head=head, operation=operation)
    if existing is not None:
        return existing

    try:
        pr = github.open_pull_request(title=title, body=body, head=head, base=base, draft=draft)
        return ReconciledPullRequest(pr=pr, adopted=False)
    except GitHubError as e:
        if not _is_ambiguous(e):
            raise  # A definitive refusal (protected branch, validation): not ours to reinterpret.
        # The create may have landed while its response was lost. One
        # reconciliation read decides: adopt what GitHub has, or hold.
        found = _lookup(github, head=head, operation=operation)
        if found is not None:
            return _adopt_or_hold(found, head=head, operation=operation, via="post-error lookup")
        raise AmbiguousOutcomeError(
            f"{operation}: creating the PR for branch {head!r} failed "
            f"ambiguously ({e}) and no PR for the branch can be found; "
            "the outcome is unprovable — holding for a human with the "
            "evidence, not retrying blind",
            evidence={"operation": operation, "head": head, "create_error": str(e)[:300]},
        ) from e


def settled_merge_state(github: Any, *, number: int, reads: int = 5) -> str:
    """Read a PR's merge state until it settles (D2 lost-response rule).

    Returns ``"merged"`` (GitHub shows the PR merged), ``"unmerged"``
    (GitHub shows it closed without merging — a proven non-merge), or
    ``"unproven"``. An *open* read is never proof the merge failed: the
    first read after a lost merge response can still show the PR open
    while the merge is landing, so open reads are re-read up to
    ``reads`` times and only a merged/closed state settles the question.
    A read failure likewise proves nothing and counts toward the bound.
    """
    for _ in range(max(1, reads)):
        try:
            pr = github.get_pull_request(number)
        except Exception:  # noqa: BLE001 — an unreadable state proves nothing
            continue
        if bool(getattr(pr, "merged", False)):
            return "merged"
        if str(getattr(pr, "state", "")).lower() == "closed":
            return "unmerged"
        # Still open: not settled — keep re-reading within the bound.
    return "unproven"


def adopted_merge(github: Any, *, number: int) -> bool:
    """True only when GitHub positively shows PR ``number`` as merged.

    The read-side half of merge reconciliation, for callers whose merge
    response was lost: GitHub is the origin for PR facts, so its state
    settles what the lost response could not. Any failure to read —
    including a duck-typed client without the method — is *not* proof
    of a merge and returns False; the caller keeps its existing
    blocked/handed-to-owner path.
    """
    try:
        pr = github.get_pull_request(number)
    except Exception:  # noqa: BLE001 — an unreadable state proves nothing
        return False
    return bool(getattr(pr, "merged", False))
