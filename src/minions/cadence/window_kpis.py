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

Readings use the one shared contract in ``snapshot``: they bind to the
window's ``CutoffReceipt`` (bounds, cutoff time, watermark, evidence
digest) by its receipt id, are produced only for frozen definitions whose
source is ``computed`` and whose scope is this repository
(``repo:<owner/name>``), carry that definition's version, and hold one
evidence id per sample. Each definition's own minimum sample count
applies. Pure: receipts in, readings out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from minions.cadence.snapshot import CutoffReceipt, KpiDefinition, KpiReading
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
    """The bound cutoff the readings are for, the repository they cover,
    and whether every source page was read with nothing capped."""

    cutoff: CutoffReceipt
    repo: str
    complete: bool

    @property
    def tenant_id(self) -> str:
        return self.cutoff.tenant_id

    @property
    def project_id(self) -> str:
        return self.cutoff.project_id

    @property
    def start(self) -> datetime:
        return self.cutoff.window_start

    @property
    def end(self) -> datetime:
        return self.cutoff.window_end

    @property
    def cutoff_at(self) -> datetime:
        return self.cutoff.cutoff_at

    @property
    def scope(self) -> str:
        return f"repo:{self.repo.strip().lower()}"

    def usable(self) -> bool:
        return self.complete and self.cutoff.complete and bool(self.repo.strip())

    def inside(self, at: datetime) -> bool:
        return self.start <= at < self.end


@dataclass(frozen=True)
class CiRunReceipt:
    """One completed CI run attempt, as observed by a scoped adapter for
    one tenant and project. A run attempt is one sample, whatever head it
    reports; two different records for one attempt make the metric unknown."""

    tenant_id: str
    project_id: str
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
        return f"run:{self.repo.strip().lower()}:{self.run_id.strip()}:{self.attempt}"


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


def _pr_id(r: ChangeReceipt) -> str:
    pr = canonical_pr(r.pr_url)
    return pr[1] if pr else ""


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


def _reading(src: WindowSource, d: KpiDefinition, value: float | None,
             ids: tuple[str, ...]) -> KpiReading:  # fmt: skip
    c = src.cutoff
    return KpiReading(
        c.tenant_id, c.project_id, c.window_index, c.receipt_id, d.key, d.version,
        _scaled(d, value), len(ids), ids, "computed", scope=src.scope, definition_digest=d.digest,
    )  # fmt: skip


# The units each formula can report in, with the factor from its native
# unit (a percentage, or minutes for CI duration). A definition frozen in
# any other unit gets no reading, so the snapshot records it as unknown
# instead of judging a number in the wrong unit.
SUPPORTED_UNITS: dict[str, dict[str, float]] = {
    "ci_pass_rate": {"%": 1.0},
    "ci_duration": {"min": 1.0, "minutes": 1.0, "s": 60.0, "seconds": 60.0},
    "changes_with_tests": {"%": 1.0},
    "rework_rate": {"%": 1.0},
}


def _scaled(d: KpiDefinition, value: float | None) -> float | None:
    return None if value is None else value * SUPPORTED_UNITS[d.key][d.unit]


def _ours(definitions: Iterable[KpiDefinition], src: WindowSource,
          keys: Sequence[str]) -> dict[str, KpiDefinition]:  # fmt: skip
    """The computed definitions for this repository, one per key; a key
    with two definitions is left out, so the snapshot records the conflict."""
    seen: dict[str, set[KpiDefinition]] = {}
    for d in definitions:
        if (
            d.key in keys
            and d.source == "computed"
            and d.scope == src.scope
            and d.unit in SUPPORTED_UNITS.get(d.key, {})
        ):
            seen.setdefault(d.key, set()).add(d)
    return {
        k: next(iter(v)) for k, v in seen.items() if len(v) == 1 and next(iter(v)).min_samples >= 1
    }


def _ci_done(receipts: Iterable[CiRunReceipt], src: WindowSource) -> list[CiRunReceipt] | None:
    """The window's CI samples, or None when any receipt is unprovable.

    Every receipt for this repository observed by the cutoff is grouped by
    its attempt first, so two different records for one attempt are a
    conflict even when one of them falls outside the window or has a
    conclusion that is not counted. Only then are the window and the
    counted conclusions selected. A receipt observed after the cutoff is a
    legitimate late arrival and is left out before grouping."""
    by_id: dict[str, CiRunReceipt] = {}
    for r in receipts:
        times = (r.completed_at, r.observed_at) + ((r.started_at,) if r.started_at else ())
        if not all(_utc(t) for t in times) or not r.repo.strip() or not r.run_id.strip():
            return None
        if r.started_at is not None and r.started_at > r.completed_at:
            return None
        if r.attempt < 1 or not r.head_sha.strip():
            return None
        if r.observed_at < r.completed_at:
            return None  # observed before it completed: not a real observation
        if (r.tenant_id, r.project_id) != (src.tenant_id, src.project_id):
            return None  # a receipt from another scope: the source is mixed
        if r.repo.strip().lower() != src.repo.strip().lower():
            continue
        if r.observed_at > src.cutoff_at:
            continue  # observed after the cutoff: never counted as on time
        prev = by_id.get(r.sample_id)
        if prev is not None and prev != r:
            return None
        by_id[r.sample_id] = r
    return [
        by_id[k]
        for k in sorted(by_id)
        if by_id[k].conclusion in rules.COUNTED_CONCLUSIONS and src.inside(by_id[k].completed_at)
    ]


def ci_readings(receipts: Iterable[CiRunReceipt], src: WindowSource,
                definitions: Iterable[KpiDefinition]) -> dict[str, KpiReading]:  # fmt: skip
    """``ci_pass_rate`` and ``ci_duration`` for the window; nothing (so the
    snapshot records unknown) when the source or any receipt is unprovable."""
    defs = _ours(definitions, src, ("ci_pass_rate", "ci_duration"))
    if not defs or not src.usable():
        return {}
    done = _ci_done(receipts, src)
    if done is None:
        return {}
    out: dict[str, KpiReading] = {}
    if (d := defs.get("ci_pass_rate")) is not None:
        rows = [{"conclusion": r.conclusion, "html_url": ""} for r in done]
        rate = rules.ci_pass_rate_of(rows, d.min_samples)
        ids = tuple(r.sample_id for r in done)
        out[d.key] = _reading(src, d, rate.value if rate else None, ids)
    if (d := defs.get("ci_duration")) is not None:
        timed = [r for r in done if r.started_at is not None]
        minutes = [
            (r.completed_at - r.started_at).total_seconds() / 60 for r in timed if r.started_at
        ]
        dur = rules.ci_duration_of(minutes, d.min_samples)
        ids = tuple(r.sample_id for r in timed)
        out[d.key] = _reading(src, d, dur.value if dur else None, ids)
    return out


def change_readings(receipts: Iterable[ChangeReceipt], src: WindowSource,
                    definitions: Iterable[KpiDefinition]) -> dict[str, KpiReading]:  # fmt: skip
    """``changes_with_tests`` (verified merges in the window) and
    ``rework_rate`` (changes completed in the window), each PR once."""
    defs = _ours(definitions, src, ("changes_with_tests", "rework_rate"))
    if not defs or not src.usable():
        return {}
    by_pr: dict[str, ChangeReceipt] = {}
    for r in receipts:
        times = [r.completed_at, r.observed_at] + ([r.merged_at] if r.merged_at else [])
        pr = canonical_pr(r.pr_url)
        if not all(_utc(t) for t in times) or pr is None:
            return {}
        if (r.tenant_id, r.project_id) != (src.tenant_id, src.project_id):
            return {}  # a receipt from another scope: the source is mixed
        if pr[0] != r.repo.strip().lower():
            return {}  # the PR URL names another repository than the receipt claims
        if any(r.observed_at < t for t in times):
            return {}  # observed before the event it reports
        if pr[0] != src.repo.strip().lower() or r.observed_at > src.cutoff_at:
            continue
        key = pr[1]
        norm = replace(r, repo=pr[0], pr_url=key)  # one PR however its URL was spelled
        prev = by_pr.get(key)
        if prev is not None and prev != norm:
            return {}
        by_pr[key] = norm
    merged = [
        r for k, r in sorted(by_pr.items())
        if r.pr_state == "merged" and r.merge_verified and r.merged_at is not None
        and src.inside(r.merged_at) and not r.dry_run and not r.skipped
    ]  # fmt: skip
    opened = [
        r for k, r in sorted(by_pr.items())
        if not r.dry_run and not r.skipped and src.inside(r.completed_at)
    ]  # fmt: skip
    code = [r for r in merged if rules.code_changes([r])]
    out: dict[str, KpiReading] = {}
    if (d := defs.get("changes_with_tests")) is not None:
        tests = rules.changes_with_tests_of(list(merged), d.min_samples)
        ids = tuple(_pr_id(r) for r in code)
        out[d.key] = _reading(src, d, tests.value if tests else None, ids)
    if (d := defs.get("rework_rate")) is not None:
        rework = rules.rework_rate_of(list(opened), d.min_samples)
        ids = tuple(_pr_id(r) for r in opened)
        out[d.key] = _reading(src, d, rework.value if rework else None, ids)
    return out
