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

from minions.resilience.picture import ProjectPicture, ReadOutcome
from minions.resilience.progress import ProgressState, classify_progress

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
NEW_TENANT_GRACE = timedelta(hours=48)


@dataclass(frozen=True)
class Observation:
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
    state, reason = classify_progress(p)
    if state in (ProgressState.NON_ACTIONABLE, ProgressState.VERIFIED_EMPTY):
        return []
    if (
        state is ProgressState.HEALTHY
        and not p.has_crew_pr_ever
        and p.onboarded_at is not None
        and now - p.onboarded_at >= NEW_TENANT_GRACE
    ):
        state, reason = ProgressState.CREW_FAILURE, "no crew PR since onboarding"
    if state is ProgressState.HEALTHY:
        return []
    return [
        _obs(
            p,
            "no_progress",
            f"no_progress:{state.value}",
            repo_id=None,
            items=p.due_items,
            evidence=(f"picture:{p.generation}",),
            label=state.value,
            reason=reason,
        )
    ]


def same_failure(p: ProjectPicture, now: datetime) -> list[Observation]:
    by_key: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    repos: dict[str, set[str | None]] = defaultdict(set)
    for a in p.attempts:
        if a.outcome != "failed" or a.failure is None or a.failure.key is None:
            continue
        if now - a.at > WINDOW:
            continue
        by_key[a.failure.key][a.item].add(a.attempt_id)
        repos[a.failure.key].add(a.repo_id)
    out: list[Observation] = []
    for key, items in by_key.items():
        total = sum(len(ids) for ids in items.values())
        worst = max(len(ids) for ids in items.values())
        if worst < SAME_ON_ITEM and total < SAME_ACROSS:
            continue
        repo_set = repos[key]
        repo = next(iter(repo_set)) if len(repo_set) == 1 else None
        out.append(
            _obs(
                p,
                "same_failure",
                f"failure:{key}",
                repo_id=repo,
                items=tuple(items),
                evidence=tuple(i for ids in items.values() for i in ids),
                label="repeat",
                reason=f"{total} unique failed attempts with one failure identity in 24h",
            )
        )
    return out


def correlated_failure(p: ProjectPicture, now: datetime) -> list[Observation]:
    del now
    if p.prs_read is not ReadOutcome.COMPLETE:
        return []
    shared: dict[tuple[str, str, str, str], list[int]] = defaultdict(list)
    for pr in p.open_prs:
        for c in pr.checks:
            if c.conclusion == "failure" and c.failure is not None and c.failure.key:
                shared[(pr.repo_id, c.workflow, c.name, c.failure.key)].append(pr.number)
    out: list[Observation] = []
    for (repo, workflow, name, key), numbers in shared.items():
        prs = sorted(set(numbers))
        head = p.head_failure(workflow, name)
        on_main = (
            p.head_checks_read is ReadOutcome.COMPLETE
            and head is not None
            and head.failure is not None
            and head.failure.key == key
            and p.head_sha is not None
            and head.sha == p.head_sha
        )
        if len(prs) < 2 and not on_main:
            continue
        # Corroborated = the same pinned check fails on a fresh default head
        # with the same identity. That is a shared failure, not proof that
        # main caused any one PR's failure (D1): causation is a later,
        # separate judgment.
        label = "shared_on_default_head" if on_main else "hypothesis"
        out.append(
            _obs(
                p,
                "correlated_failure",
                f"failure:{key}",
                repo_id=repo,
                items=tuple(f"pr:{repo}#{n}" for n in prs),
                evidence=tuple(f"check:{repo}#{n}:{workflow}/{name}" for n in prs),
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
            reason=c.detail or f"{c.kind} claim disagrees with its artifact",
        )
        for c in p.claims
        if c.agrees is False
    ]


def unconsumed_owner_input(p: ProjectPicture, now: datetime) -> list[Observation]:
    out: list[Observation] = []
    for o in p.owner_inputs:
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
    redone: dict[str, set[str]] = defaultdict(set)
    for a in p.attempts:
        if a.outcome in ("withdrawn", "replaced") and now - a.at <= WINDOW:
            redone[a.item].add(a.attempt_id)
    for item, ids in redone.items():
        if len(ids) >= CHURN_THRESHOLD:
            out.append(
                _obs(
                    p,
                    "churn",
                    f"churn:{item}",
                    repo_id=None,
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
    out: list[Observation] = []
    for d in DETECTORS:
        out.extend(d(p, now))
    return out
