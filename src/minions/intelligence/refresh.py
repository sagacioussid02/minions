"""Keep every project's knowledge baseline current (company-knowledge K-1, K-2).

One function, :func:`refresh`, is used by every trigger (after a verified
merge, daily, and before planning). It is deterministic: it reads the pinned
checkout through Git objects, GitHub metadata already fetched by the caller and
the owner's approved direction, and calls no model. It writes only intelligence
records, and only when the inputs changed (fingerprint skip).

A legacy project gets a baseline too, keyed by the uuid and generation its
``tenant_projects`` row already carries. Its startup mode, enrollment and the
0045 starting snapshot are never touched here: weekly planning still writes
that snapshot, so this never calls ``commit_first_baseline``.

``MINIONS_INTELLIGENCE_REFRESH=off`` stops every refresh; planning then behaves
exactly as it did before this change.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from minions.intelligence.collect import (
    GitHubInputs,
    GitSnapshot,
    OwnerInputs,
    collect_all,
    source_revisions,
)
from minions.intelligence.rubric import RUBRIC_VERSION, score_version
from minions.intelligence.store import IntegrityError, IntelligenceStoreLike
from minions.intelligence.versioning import DomainRead, next_version
from minions.startup.identity import ProjectRef

SWITCH = "MINIONS_INTELLIGENCE_REFRESH"

Outcome = Literal["written", "would_write", "unchanged", "lost_race", "failed", "skipped"]
Reason = Literal["merge", "daily", "planning", "manual"]
REASONS: tuple[Reason, ...] = ("merge", "daily", "planning", "manual")


def refresh_enabled() -> bool:
    """On unless the switch is exactly ``off`` (case and spaces ignored)."""
    return (os.environ.get(SWITCH) or "").strip().lower() != "off"


@dataclass(frozen=True)
class RefreshResult:
    outcome: Outcome
    reason: str
    baseline_id: str | None = None
    version: int | None = None
    previous_version: int | None = None
    disposition: str | None = None
    facts: int = 0
    gaps: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return self.outcome == "written"

    def summary(self) -> str:
        head = {
            "written": f"wrote v{self.version}",
            "would_write": f"would write v{self.version}",
            "unchanged": "unchanged",
            "lost_race": "another refresh won",
            "failed": "nothing written",
            "skipped": "skipped",
        }[self.outcome]
        bits = [head]
        if self.disposition:
            bits.append(self.disposition)
        if self.facts:
            bits.append(f"{self.facts} facts")
        if self.gaps:
            bits.append("gaps: " + "; ".join(self.gaps))
        return f"{', '.join(bits)} ({self.reason})"


def input_fingerprint(reads: Sequence[DomainRead], generation: int) -> str:
    """A digest of what the collectors found, not of when they looked.

    Observation times and the GitHub read time are left out, so an unchanged
    project fingerprints the same every day and the daily refresh writes
    nothing. Fact content, sources and their revisions, read results and gaps
    are all in, so any real change writes a version."""
    payload: list[Any] = [generation]
    for r in sorted(reads, key=lambda r: r.domain):
        payload.append(
            [
                r.domain,
                r.read,
                r.gap,
                sorted(
                    (
                        d.domain,
                        d.subject,
                        json.dumps(d.value, sort_keys=True, default=str),
                        d.classification,
                        d.kind,
                        d.evidence_type,
                        d.source,
                        # The checkout's revision is the SHA, which is content;
                        # GitHub's is a read time, which is not.
                        d.source_revision if d.source == "checkout" else None,
                        d.digest,
                        d.sensitivity,
                    )
                    for d in r.facts
                ),
            ]
        )
    return hashlib.sha256(json.dumps(payload, default=str).encode()).hexdigest()


Transaction = Callable[[], AbstractContextManager[Any]]


@contextmanager
def _no_transaction() -> Iterator[None]:
    yield None


def refresh(
    store: IntelligenceStoreLike,
    ref: ProjectRef,
    *,
    snapshot: GitSnapshot,
    github: GitHubInputs,
    owner: OwnerInputs,
    reason: str,
    now: datetime | None = None,
    dry_run: bool = False,
    transaction: Transaction | None = None,
    operation_id: str | None = None,
) -> RefreshResult:
    """Write the next version for ``ref`` when its inputs changed.

    ``transaction`` (Postgres: ``db.connection.connect``) makes the insert and
    the promotion one write: a refresh that loses the promotion race leaves no
    orphan version behind. A failed baseline (nothing could be read) is never
    written, because it could never be promoted."""
    if not refresh_enabled():
        return RefreshResult("skipped", f"{reason}; {SWITCH} is off")
    at = now or datetime.now(tz=UTC)
    cur = store.current(ref.tenant_id, ref.project_id, ref.generation)
    previous = previous_facts = None
    if cur is not None:
        got = store.get_version(cur.baseline_id)
        if got is not None:
            previous, previous_facts, _ = got

    reads = collect_all(snapshot, github, owner, at)
    fp = input_fingerprint(reads, ref.generation)
    nv = next_version(
        tenant_id=ref.tenant_id,
        project_id=ref.project_id,
        generation=ref.generation,
        previous=previous,
        previous_facts=previous_facts or (),
        reads=reads,
        source_revisions=source_revisions(snapshot, github, owner),
        input_fingerprint=fp,
        repo_sha=snapshot.sha,
        operation_id=operation_id,
        rubric_version=RUBRIC_VERSION,
        now=at,
    )
    prev_v = previous.version if previous else None
    if nv is None:
        return RefreshResult(
            "unchanged",
            reason,
            baseline_id=cur.baseline_id if cur else None,
            version=prev_v,
            previous_version=prev_v,
        )
    baseline, facts = nv
    gaps = tuple(baseline.disposition_reasons)
    if baseline.disposition == "failed":
        return RefreshResult(
            "failed", reason, previous_version=prev_v, disposition="failed", gaps=gaps
        )
    scores = score_version(
        tenant_id=ref.tenant_id,
        project_id=ref.project_id,
        generation=ref.generation,
        baseline_id=baseline.id,
        facts=facts,
    )
    common: dict[str, Any] = {
        "baseline_id": baseline.id,
        "version": baseline.version,
        "previous_version": prev_v,
        "disposition": baseline.disposition,
        "facts": len(facts),
        "gaps": gaps,
    }
    if dry_run:
        return RefreshResult("would_write", reason, **common)

    expected = cur.baseline_id if cur else None
    tx = transaction or _no_transaction
    try:
        with tx() as conn:
            store.insert_version(baseline, facts, scores, conn=conn)
            promoted = store.promote(baseline, expected_baseline_id=expected, conn=conn)
            if not promoted:
                if conn is not None:
                    conn.rollback()
                return RefreshResult("lost_race", reason, previous_version=prev_v)
    except IntegrityError:
        # Another refresh wrote this version number first.
        return RefreshResult("lost_race", reason, previous_version=prev_v)
    return RefreshResult("written", reason, **common)


# ---- live inputs ---------------------------------------------------------------------


def _safe(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception:  # noqa: BLE001 - an unreadable source is a gap, never "absent"
        return None


def gather_github(client: Any, sha: str, *, at: datetime | None = None) -> GitHubInputs:
    """GitHub metadata for ``sha`` through the existing client. Any read that
    fails, or no client at all, leaves that field ``None`` (a recorded gap)."""
    if client is None:
        return GitHubInputs()
    stamp = (at or datetime.now(tz=UTC)).isoformat()

    def checks() -> list[dict[str, Any]]:
        return [{**c, "head_sha": sha} for c in client.list_commit_check_runs(sha)]

    def deployments() -> list[dict[str, Any]]:
        got = client.latest_production_deployment()
        if got is None:
            return []
        _url, _at, dsha = got
        return [{"environment": "production", "state": "success", "sha": dsha}]

    def issues() -> list[dict[str, Any]]:
        return [{"number": getattr(i, "number", None)} for i in client.list_open_issues()]

    def prs() -> list[dict[str, Any]]:
        return [{"number": p.get("number")} for p in client.list_open_pull_requests()]

    return GitHubInputs(
        check_runs=_safe(checks),
        deployments=_safe(deployments),
        open_issues=_safe(issues),
        open_prs=_safe(prs),
        revision=stamp,
    )


def gather_owner(
    *, direction: Any | None, direction_read: bool, roster: Mapping[str, str] | None
) -> OwnerInputs:
    """The owner's approved goals and the configured team.

    ``direction_read`` False means the direction store could not be read (a
    gap). Read but nothing approved is an honest empty list of goals."""
    goals: list[str] | None
    revision: str | None
    if not direction_read:
        goals, revision = None, None
    elif direction is None:
        goals, revision = [], "no-approved-direction"
    else:
        goals = [g.text for g in direction.body.goals]
        revision = f"{direction.id}:v{direction.version}"
    roster_rev = None if roster is None else ",".join(sorted(roster))
    rev = "|".join(x for x in (revision, roster_rev) if x) or None
    return OwnerInputs(goals=goals, roster=roster, revision=rev)


@dataclass
class ProjectInputs:
    """Everything one live refresh needs, gathered by the caller."""

    ref: ProjectRef
    snapshot: GitSnapshot
    github: GitHubInputs
    owner: OwnerInputs
    notes: list[str] = field(default_factory=list)


__all__ = [
    "REASONS",
    "SWITCH",
    "ProjectInputs",
    "RefreshResult",
    "gather_github",
    "gather_owner",
    "input_fingerprint",
    "refresh",
    "refresh_enabled",
]
