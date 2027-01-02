"""Six shape detectors (team-resilience D2).

Pure: picture in, observations out. They look at shapes (no progress, the
same failure again, a correlated failure, said vs did, unconsumed owner
input, churn), not at failure categories, so a new kind of failure needs no
new rule. A failure the shapes do not see is unknown, not covered.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from minions.resilience.picture import (
    Attempt,
    CheckFact,
    ProjectPicture,
    ReadOutcome,
    current_checks,
)
from minions.resilience.progress import MAX_PICTURE_AGE, ProgressState, classify_progress

Detector = Literal[
    "no_progress",
    "same_failure",
    "correlated_failure",
    "said_vs_did",
    "unconsumed_owner_input",
    "churn",
]

SAME_ON_ITEM = 3
SAME_ACROSS = 5
WINDOW = timedelta(hours=24)
CHURN_THRESHOLD = 3


@dataclass(frozen=True)
class Observation:
    """One observation. Items and evidence are canonical (sorted, unique,
    non-blank) and evidence is never empty, so the same event always has
    the same receipt key: (detector, scope, cause key, evidence)."""

    detector: Detector
    tenant_id: str
    project_id: str
    repo_id: str | None
    cause_key: str
    items: tuple[str, ...]
    evidence: tuple[str, ...]  # source record ids (idempotency keys)
    label: (
        str  # crew_failure | waiting_on_owner | stopped | unknown | hypothesis | corroborated | ...
    )
    reason: str

    def __post_init__(self) -> None:
        for name in ("tenant_id", "project_id", "cause_key"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"an observation needs its {name}")
        evidence = tuple(sorted({e.strip() for e in self.evidence if e.strip()}))
        if not evidence:
            raise ValueError("an observation needs source evidence")
        object.__setattr__(self, "evidence", evidence)
        object.__setattr__(self, "items", tuple(sorted({i for i in self.items if i.strip()})))

    @property
    def receipt_key(self) -> tuple[str, str, str, str | None, str, tuple[str, ...]]:
        return (
            self.detector,
            self.tenant_id,
            self.project_id,
            self.repo_id,
            self.cause_key,
            self.evidence,
        )


def _obs(
    p: ProjectPicture,
    detector: Detector,
    cause_key: str,
    *,
    repo_id: str | None,
    items: tuple[str, ...],
    evidence: tuple[str, ...],
    label: str,
    reason: str,
) -> Observation:
    return Observation(
        detector=detector,
        tenant_id=p.scope.tenant_id,
        project_id=p.scope.project_id,
        repo_id=repo_id,
        cause_key=cause_key,
        items=tuple(sorted(set(items))),
        evidence=tuple(sorted(set(evidence))),
        label=label,
        reason=reason,
    )


def no_progress(p: ProjectPicture, now: datetime) -> list[Observation]:
    """The picture's own repository's delivery state. Nothing due is not a
    failure; a due, authorized deliverable with no verified delivery is,
    however new the project (no grace hides a known miss)."""
    state, reason = classify_progress(p, now)
    if state in (ProgressState.NON_ACTIONABLE, ProgressState.VERIFIED_EMPTY, ProgressState.HEALTHY):
        return []
    return [
        _obs(
            p,
            "no_progress",
            f"no_progress:{state.value}",
            repo_id=p.scope.repo_id,
            items=p.due_items,
            evidence=(f"picture:{p.generation}",),
            label=state.value,
            reason=reason,
        )
    ]


def _in_window(at: datetime, now: datetime) -> bool:
    return timedelta(0) <= now - at <= WINDOW


def _bound_attempts(p: ProjectPicture, now: datetime) -> list[Attempt]:
    """Attempts inside the window, once per attempt id. An id bound to two
    different items, repositories or outcomes is a conflict: it is dropped,
    never counted, so a replayed receipt cannot inflate a count."""
    if p.attempts_read is not ReadOutcome.COMPLETE:
        return []
    seen: dict[str, Attempt] = {}
    conflicted: set[str] = set()
    for a in p.attempts:
        if not a.attempt_id.strip() or not a.item.strip():
            continue
        prev = seen.get(a.attempt_id)
        if prev is None:
            seen[a.attempt_id] = a
        elif prev != a:
            # Only an exact replay collapses. Any difference in item, repo,
            # source, time, outcome, failure or provenance is a conflict.
            conflicted.add(a.attempt_id)
    return [a for i, a in seen.items() if i not in conflicted and _in_window(a.at, now)]


def same_failure(p: ProjectPicture, now: datetime) -> list[Observation]:
    """A known identity failing on unique attempts, per repository: the
    attempts of two repositories never add up into one repeat."""
    groups: dict[tuple[str | None, str], dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for a in _bound_attempts(p, now):
        if a.outcome != "failed" or a.failure is None or a.failure.key is None:
            continue
        groups[(a.repo_id, a.failure.key)][a.item].add(a.attempt_id)
    out: list[Observation] = []
    for (repo, key), items in groups.items():
        ids = {i for s in items.values() for i in s}
        worst = max(len(s) for s in items.values())
        if worst < SAME_ON_ITEM and len(ids) < SAME_ACROSS:
            continue
        out.append(
            _obs(
                p,
                "same_failure",
                f"failure:{key}",
                repo_id=repo,
                items=tuple(items),
                evidence=tuple(ids),
                label="repeat",
                reason=f"{len(ids)} unique failed attempts with one failure identity in 24h",
            )
        )
    return out


def correlated_failure(p: ProjectPicture, now: datetime) -> list[Observation]:
    """Open PRs failing one pinned check with one identity at their own
    current head. The default head corroborates only PRs in the picture's
    own (default) repository, only from a fresh, complete read of the exact
    current head. A match is a shared failure, never proof of its cause."""
    if p.prs_read is not ReadOutcome.COMPLETE:
        return []
    fresh = p.fresh(now, MAX_PICTURE_AGE)
    shared: dict[tuple[str, str, str, str], dict[int, CheckFact]] = defaultdict(dict)
    for pr in p.open_prs:
        if pr.checks_read is not ReadOutcome.COMPLETE:
            continue  # an incomplete read of a PR's checks proves nothing
        for c in current_checks(pr.checks, pr.head_sha).values():
            if c.conclusion == "failure" and c.failure is not None and c.failure.key:
                shared[(pr.repo_id, c.workflow, c.name, c.failure.key)][pr.number] = c
    out: list[Observation] = []
    for (repo, workflow, name, key), by_pr in shared.items():
        prs = sorted(by_pr)
        head = p.head_failure(workflow, name) if repo == p.scope.repo_id else None
        on_main = (
            fresh and head is not None and head.failure is not None and head.failure.key == key
        )
        if len(prs) < 2 and not on_main:
            continue
        label = "shared_on_default_head" if on_main else "hypothesis"
        evidence = [f"check:{repo}#{n}@{by_pr[n].sha}:{by_pr[n].run_id}" for n in prs]
        if on_main and head is not None:
            evidence.append(f"check:{repo}@{head.sha}:{head.run_id}")
        out.append(
            _obs(
                p,
                "correlated_failure",
                f"failure:{key}",
                repo_id=repo,
                items=tuple(f"pr:{repo}#{n}" for n in prs),
                evidence=tuple(evidence),
                label=label,
                reason=f"{len(prs)} open PR(s) share a failing {workflow}/{name}"
                + (" that also fails on the default head" if on_main else ""),
            )
        )
    return out


def said_vs_did(p: ProjectPicture, now: datetime) -> list[Observation]:
    del now
    return [
        _obs(
            p,
            "said_vs_did",
            f"claim:{c.claim_id}",
            repo_id=None,
            items=(c.item,),
            evidence=(c.claim_id,),
            label=c.kind,
            reason=f"{c.kind} claim disagrees with its artifact",
        )
        for c in p.claims
        if c.agrees is False
    ]


def unconsumed_owner_input(p: ProjectPicture, now: datetime) -> list[Observation]:
    out: list[Observation] = []
    for o in p.owner_inputs:
        if o.at > now:
            continue
        overdue = not o.acted_on and now - o.at > timedelta(hours=o.window_hours)
        if overdue or not o.matched_option:
            out.append(
                _obs(
                    p,
                    "unconsumed_owner_input",
                    f"owner_input:{o.input_id}",
                    repo_id=None,
                    items=(o.item,),
                    evidence=(o.input_id,),
                    label="unmatched" if not o.matched_option else "not_acted_on",
                    reason="owner answer matched no option"
                    if not o.matched_option
                    else "owner input has no later record acting on it",
                )
            )
    return out


def churn(p: ProjectPicture, now: datetime) -> list[Observation]:
    out: list[Observation] = []
    redone: dict[tuple[str | None, str], set[str]] = defaultdict(set)
    for a in _bound_attempts(p, now):
        if a.outcome in ("withdrawn", "replaced"):
            redone[(a.repo_id, a.item)].add(a.attempt_id)
    for (repo, item), ids in redone.items():
        if len(ids) >= CHURN_THRESHOLD:
            out.append(
                _obs(
                    p,
                    "churn",
                    f"churn:{item}",
                    repo_id=repo,
                    items=(item,),
                    evidence=tuple(ids),
                    label="repeated",
                    reason=f"{len(ids)} withdraw/replace records in 24h",
                )
            )
    if p.prs_read is ReadOutcome.COMPLETE:
        by_order: dict[tuple[str, str], list[int]] = defaultdict(list)
        files: dict[tuple[str, int], set[str]] = {}
        for pr in p.open_prs:
            if pr.crew_authored and pr.order_id and pr.files_read is ReadOutcome.COMPLETE:
                by_order[(pr.repo_id, pr.order_id)].append(pr.number)
                files[(pr.repo_id, pr.number)] = set(pr.files)
        for (repo, order), numbers in by_order.items():
            nums = sorted(set(numbers))
            overlapping = {
                n
                for i, n in enumerate(nums)
                for m in nums[i + 1 :]
                if files[(repo, n)] & files[(repo, m)]
                for n in (n, m)
            }
            if len(overlapping) >= 2:
                prs = sorted(overlapping)
                out.append(
                    _obs(
                        p,
                        "churn",
                        f"duplicate:{repo}:{order}",
                        repo_id=repo,
                        items=tuple(f"pr:{repo}#{n}" for n in prs),
                        evidence=tuple(f"pr:{repo}#{n}" for n in prs),
                        label="duplicate_prs",
                        reason=f"{len(prs)} open crew PRs from one order touch overlapping files",
                    )
                )
    return out


DETECTORS = (
    no_progress,
    same_failure,
    correlated_failure,
    said_vs_did,
    unconsumed_owner_input,
    churn,
)


def detect_all(p: ProjectPicture, now: datetime) -> list[Observation]:
    """Every detector over one fresh picture. A stale (or future) picture
    yields only its unknown delivery state: old facts never corroborate."""
    if not p.fresh(now, MAX_PICTURE_AGE):
        return no_progress(p, now)
    out: list[Observation] = []
    for d in DETECTORS:
        out.extend(d(p, now))
    return out
