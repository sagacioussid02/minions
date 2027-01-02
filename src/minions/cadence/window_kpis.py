"""Sprint-window KPI readings (sprint-cadence-followups D4b, r6).

The leadership-KPI formulas (``kpis.rules``) fed a bounded input set
instead of their 14-day rolling selection:

- only records of the window's repository (when a record names one);
- only events completed or merged in ``[start, end)``: a CI run by its
  completion time, a merged change by its merge time, an engineer run by
  its completion time;
- each sample once, by its identity (run id and attempt, or PR URL);
- only from a source read at or after the window end and read completely;
  otherwise there is no reading and the snapshot records the KPI unknown.

No pre-window or post-end fact counts. Pure: inputs in, readings out.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from minions.cadence.snapshot import KpiReading
from minions.kpis import rules


@dataclass(frozen=True)
class WindowSource:
    """How a source was read for this window."""

    repo: str
    start: datetime
    end: datetime
    read_at: datetime
    complete: bool  # every page read, nothing capped

    def usable(self) -> bool:
        return self.complete and self.read_at >= self.end and self.start < self.end

    def inside(self, at: datetime | None) -> bool:
        return at is not None and self.start <= at < self.end


def _at(s: object) -> datetime | None:
    return rules.parse_time(str(s or "")) if s else None


def _ci_done(runs: Iterable[dict[str, Any]], src: WindowSource) -> list[dict[str, Any]]:
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for r in runs:
        repo = r.get("repository")
        if repo is not None and str(repo).lower() != src.repo.lower():
            continue
        if r.get("status") != "completed":
            continue
        if str(r.get("conclusion")) not in rules.COUNTED_CONCLUSIONS:
            continue
        if not src.inside(_at(r.get("updated_at"))):
            continue
        raw_id = r.get("id")
        rid = "" if raw_id is None else str(raw_id).strip()
        if not rid:
            continue
        seen.setdefault((rid, str(r.get("run_attempt") or "1")), r)
    return [seen[k] for k in sorted(seen)]


def ci_readings(
    runs: Iterable[dict[str, Any]], src: WindowSource, min_samples: int
) -> dict[str, KpiReading]:
    """``ci_pass_rate`` and ``ci_duration`` for the window, or nothing when
    the source is not usable."""
    if not src.usable():
        return {}
    done = _ci_done(runs, src)
    ids = tuple(f"run:{r['id']}" for r in done)
    rate = rules.ci_pass_rate_of(done, min_samples)
    minutes = rules.ci_minutes(done)
    dur = rules.ci_duration_of(minutes, min_samples)
    return {
        "ci_pass_rate": KpiReading("ci_pass_rate", rate.value if rate else None, len(done), ids),
        "ci_duration": KpiReading("ci_duration", dur.value if dur else None, len(minutes), ids),
    }


def _pr_key(r: rules.RunLike) -> str | None:
    return r.pr_url.strip() if r.pr_url and r.pr_url.strip() else None


def _in_repo(r: rules.RunLike, src: WindowSource) -> bool:
    repo = getattr(r, "repo", None)
    return repo is None or str(repo).lower() == src.repo.lower()


def change_readings(
    runs: Iterable[rules.RunLike], src: WindowSource, min_samples: int
) -> dict[str, KpiReading]:
    """``changes_with_tests`` (by merge time) and ``rework_rate`` (by
    completion time) for the window, each PR once."""
    if not src.usable():
        return {}
    merged: dict[str, rules.RunLike] = {}
    opened: dict[str, rules.RunLike] = {}
    for r in runs:
        key = _pr_key(r)
        if key is None or not _in_repo(r, src):
            continue
        if r.pr_state == "merged" and src.inside(r.merged_at):
            merged.setdefault(key, r)
        if not r.dry_run and not r.skipped and src.inside(r.completed_at):
            opened.setdefault(key, r)
    m = [merged[k] for k in sorted(merged)]
    o = [opened[k] for k in sorted(opened)]
    tests = rules.changes_with_tests_of(m, min_samples)
    rework = rules.rework_rate_of(o, min_samples)
    return {
        "changes_with_tests": KpiReading(
            "changes_with_tests",
            tests.value if tests else None,
            rules.code_changes(m),
            tuple(sorted(merged)),
        ),
        "rework_rate": KpiReading(
            "rework_rate", rework.value if rework else None, len(o), tuple(sorted(opened))
        ),
    }
