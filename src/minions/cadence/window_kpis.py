"""Sprint-window KPI readings (sprint-cadence-followups D4b, r6/r7).

The leadership-KPI formulas (``kpis.rules``) fed a bounded, proven input
set instead of their 14-day rolling selection. Inputs are typed receipts,
not raw API rows, and every rule fails closed:

- a receipt counts only in its window's tenant, project and repository;
  a receipt whose scope cannot be established makes the metric unknown;
- only events completed (a CI run's completion time) or merged (a change's
  merge time) in ``[start, end)``;
- only receipts **observed** by the cutoff (``observed_at <= cutoff_at``):
  a later observation is never presented as on time;
- each sample once by its exact identity (repo, run, attempt, head; or the
  canonical PR URL); the same identity with two different payloads makes
  the metric unknown, whatever the input order;
- naive or out-of-order timestamps make the metric unknown instead of
  crashing the close; dry-run, skipped or unverified merges never count.

Readings carry the window's tenant, project, index, cutoff evidence id and
the frozen definition version, with one evidence id per sample, which is
the contract ``snapshot.KpiReading`` checks. Pure: receipts in, readings out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from minions.cadence.snapshot import KpiReading
from minions.kpis import rules

_PR_URL = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)/?$")


def _utc(t: datetime | None) -> bool:
    return t is not None and t.tzinfo is not None and t.utcoffset() == timedelta(0)


def canonical_pr(url: str | None) -> tuple[str, str] | None:
    """(owner/repo lower-cased, canonical PR URL) of a GitHub PR URL."""
    m = _PR_URL.match((url or "").strip())
    if m is None:
        return None
    repo = f"{m.group(1)}/{m.group(2)}".lower().removesuffix(".git")
    return repo, f"https://github.com/{repo}/pull/{int(m.group(3))}"


@dataclass(frozen=True)
class WindowSource:
    """The window the readings are for, and how its sources were read."""

    tenant_id: str
    project_id: str
    window_index: int
    repo: str
    start: datetime
    end: datetime
    cutoff_at: datetime
    cutoff_evidence: str
    complete: bool  # every source page read, nothing capped

    def usable(self) -> bool:
        return (
            self.complete
            and bool(self.cutoff_evidence.strip())
            and all(_utc(t) for t in (self.start, self.end, self.cutoff_at))
            and self.start < self.end <= self.cutoff_at
        )

    def inside(self, at: datetime) -> bool:
        return self.start <= at < self.end


@dataclass(frozen=True)
class CiRunReceipt:
    """One completed CI run attempt, as observed by a scoped adapter."""

    repo: str
    run_id: str
    attempt: int
    head_sha: str
    conclusion: str
    started_at: datetime | None
    completed_at: datetime
    observed_at: datetime

    @property
    def sample_id(self) -> str:
        return f"run:{self.repo.lower()}:{self.run_id}:{self.attempt}:{self.head_sha}"


@dataclass  # not frozen: kpis.rules.RunLike declares plain attributes
class ChangeReceipt:
    """One crew change (PR), scoped to its tenant, project and repository.

    Satisfies ``kpis.rules.RunLike`` so the same formulas apply."""

    tenant_id: str
    project_id: str
    repo: str
    pr_url: str | None  # canonical (validated); typed Optional to match RunLike
    pr_state: str | None
    merged_at: datetime | None
    merge_verified: bool  # the merge was read from GitHub, not claimed locally
    completed_at: datetime
    observed_at: datetime
    files_changed: list[str] = field(default_factory=list)
    review_round: int = 0
    dry_run: bool = False
    skipped: bool = False


def change_receipt(run: Any, *, tenant_id: str, project_id: str, observed_at: datetime,
                   merge_verified: bool) -> ChangeReceipt | None:  # fmt: skip
    """A receipt from an engineer-run record, or None when its scope cannot
    be established: another tenant or project, or no canonical PR URL (the
    record has no repo field, so the repository comes from the PR URL)."""
    if getattr(run, "tenant_id", None) != tenant_id or getattr(run, "project", None) != project_id:
        return None
    pr = canonical_pr(getattr(run, "pr_url", None))
    if pr is None:
        return None
    return ChangeReceipt(
        tenant_id=tenant_id,
        project_id=project_id,
        repo=pr[0],
        pr_url=pr[1],
        pr_state=getattr(run, "pr_state", None),
        merged_at=getattr(run, "merged_at", None),
        merge_verified=merge_verified,
        completed_at=run.completed_at,
        observed_at=observed_at,
        files_changed=list(getattr(run, "files_changed", []) or []),
        review_round=int(getattr(run, "review_round", 0) or 0),
        dry_run=bool(getattr(run, "dry_run", False)),
        skipped=bool(getattr(run, "skipped", False)),
    )


def _reading(src: WindowSource, key: str, version: str, value: float | None,
             ids: tuple[str, ...]) -> KpiReading:  # fmt: skip
    return KpiReading(
        src.tenant_id, src.project_id, src.window_index, src.cutoff_evidence,
        key, version, value, len(ids), ids, "window",
    )  # fmt: skip


def _ci_done(receipts: Iterable[CiRunReceipt], src: WindowSource) -> list[CiRunReceipt] | None:
    """The window's CI samples, or None when any receipt is unprovable."""
    by_id: dict[str, CiRunReceipt] = {}
    for r in receipts:
        times = (r.completed_at, r.observed_at) + ((r.started_at,) if r.started_at else ())
        if not all(_utc(t) for t in times) or not r.repo.strip() or not r.run_id.strip():
            return None
        if r.started_at is not None and r.started_at > r.completed_at:
            return None
        if r.attempt < 1 or not r.head_sha.strip():
            return None
        if r.repo.lower() != src.repo.lower():
            continue
        if r.conclusion not in rules.COUNTED_CONCLUSIONS or not src.inside(r.completed_at):
            continue
        if r.observed_at > src.cutoff_at:
            continue  # observed after the cutoff: never counted as on time
        prev = by_id.get(r.sample_id)
        if prev is not None and prev != r:
            return None
        by_id[r.sample_id] = r
    return [by_id[k] for k in sorted(by_id)]


def ci_readings(receipts: Iterable[CiRunReceipt], src: WindowSource, min_samples: int,
                versions: dict[str, str]) -> dict[str, KpiReading]:  # fmt: skip
    """``ci_pass_rate`` and ``ci_duration`` for the window; nothing (so the
    snapshot records unknown) when the source or any receipt is unprovable."""
    if min_samples < 1 or not src.usable():
        return {}
    done = _ci_done(receipts, src)
    if done is None:
        return {}
    rows = [{"conclusion": r.conclusion, "html_url": ""} for r in done]
    rate = rules.ci_pass_rate_of(rows, min_samples)
    timed = [r for r in done if r.started_at is not None]
    minutes = [(r.completed_at - r.started_at).total_seconds() / 60 for r in timed if r.started_at]
    dur = rules.ci_duration_of(minutes, min_samples)
    out: dict[str, KpiReading] = {}
    if "ci_pass_rate" in versions:
        out["ci_pass_rate"] = _reading(
            src, "ci_pass_rate", versions["ci_pass_rate"], rate.value if rate else None,
            tuple(r.sample_id for r in done),
        )  # fmt: skip
    if "ci_duration" in versions:
        out["ci_duration"] = _reading(
            src, "ci_duration", versions["ci_duration"], dur.value if dur else None,
            tuple(r.sample_id for r in timed),
        )  # fmt: skip
    return out


def change_readings(receipts: Iterable[ChangeReceipt], src: WindowSource, min_samples: int,
                    versions: dict[str, str]) -> dict[str, KpiReading]:  # fmt: skip
    """``changes_with_tests`` (verified merges in the window) and
    ``rework_rate`` (changes completed in the window), each PR once."""
    if min_samples < 1 or not src.usable():
        return {}
    by_pr: dict[str, ChangeReceipt] = {}
    for r in receipts:
        times = [r.completed_at, r.observed_at] + ([r.merged_at] if r.merged_at else [])
        if not all(_utc(t) for t in times) or canonical_pr(r.pr_url) is None:
            return {}
        if (r.tenant_id, r.project_id) != (src.tenant_id, src.project_id):
            return {}  # a receipt from another scope: the source is mixed
        if r.repo.lower() != src.repo.lower() or r.observed_at > src.cutoff_at:
            continue
        key = r.pr_url or ""
        prev = by_pr.get(key)
        if prev is not None and prev != r:
            return {}
        by_pr[key] = r
    merged = [
        r for k, r in sorted(by_pr.items())
        if r.pr_state == "merged" and r.merge_verified and r.merged_at is not None
        and src.inside(r.merged_at) and not r.dry_run and not r.skipped
    ]  # fmt: skip
    opened = [
        r for k, r in sorted(by_pr.items())
        if not r.dry_run and not r.skipped and src.inside(r.completed_at)
    ]  # fmt: skip
    tests = rules.changes_with_tests_of(list(merged), min_samples)
    rework = rules.rework_rate_of(list(opened), min_samples)
    code = [r for r in merged if rules.code_changes([r])]
    out: dict[str, KpiReading] = {}
    if "changes_with_tests" in versions:
        out["changes_with_tests"] = _reading(
            src, "changes_with_tests", versions["changes_with_tests"],
            tests.value if tests else None, tuple(r.pr_url or "" for r in code),
        )  # fmt: skip
    if "rework_rate" in versions:
        out["rework_rate"] = _reading(
            src, "rework_rate", versions["rework_rate"],
            rework.value if rework else None, tuple(r.pr_url or "" for r in opened),
        )  # fmt: skip
    return out
