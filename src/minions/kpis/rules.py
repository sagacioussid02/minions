"""The technical KPIs, computed from stored records and GitHub with no model
call (leadership-kpis D2). Pure: every function takes its inputs. Under
``MIN_SAMPLES`` a KPI is not measured, with the reason, never a zero."""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from minions.progress.paths import classify_path

MIN_SAMPLES = 3
WINDOW = timedelta(days=14)
_PASSED = frozenset({"success"})
_FAILED = frozenset({"failure", "timed_out", "startup_failure"})


@dataclass(frozen=True)
class Measured:
    value: float | None
    samples: int
    reason: str | None = None
    evidence: tuple[str, ...] = ()


class RunLike(Protocol):
    pr_url: str | None
    pr_state: str | None
    merged_at: datetime | None
    completed_at: datetime
    files_changed: list[str]
    review_round: int
    dry_run: bool
    skipped: bool


def _short(n: int) -> Measured:
    return Measured(None, n, f"only {n} in the last 14 days (needs {MIN_SAMPLES})")


def _when(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _ci_runs(runs: Iterable[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    out = []
    for r in runs:
        at = _when(str(r.get("created_at") or ""))
        if at is None or now - at > WINDOW or r.get("status") != "completed":
            continue
        if str(r.get("conclusion")) in _PASSED | _FAILED:
            out.append(r)
    return out


def ci_pass_rate(runs: Iterable[dict[str, Any]], now: datetime) -> Measured:
    done = _ci_runs(runs, now)
    if len(done) < MIN_SAMPLES:
        return _short(len(done))
    failed = [r for r in done if r["conclusion"] in _FAILED]
    return Measured(
        round(100 * (len(done) - len(failed)) / len(done), 1),
        len(done),
        evidence=tuple(str(r.get("html_url") or "") for r in failed[:5] if r.get("html_url")),
    )


def ci_duration(runs: Iterable[dict[str, Any]], now: datetime) -> Measured:
    minutes: list[float] = []
    for r in _ci_runs(runs, now):
        a, b = _when(str(r.get("run_started_at") or "")), _when(str(r.get("updated_at") or ""))
        if a is not None and b is not None and b >= a:
            minutes.append((b - a).total_seconds() / 60)
    if len(minutes) < MIN_SAMPLES:
        return _short(len(minutes))
    return Measured(round(statistics.median(minutes), 1), len(minutes))


def _merged(runs: Iterable[RunLike], now: datetime) -> list[RunLike]:
    return [
        r for r in runs
        if r.pr_state == "merged" and r.merged_at is not None and now - r.merged_at <= WINDOW
    ]  # fmt: skip


def changes_with_tests(runs: Iterable[RunLike], now: datetime) -> Measured:
    code = [
        r for r in _merged(runs, now) if any(classify_path(p) == "code" for p in r.files_changed)
    ]
    if len(code) < MIN_SAMPLES:
        return _short(len(code))
    with_tests = [r for r in code if any(classify_path(p) == "tests" for p in r.files_changed)]
    return Measured(
        round(100 * len(with_tests) / len(code), 1),
        len(code),
        evidence=tuple(r.pr_url or "" for r in code if r not in with_tests and r.pr_url)[:5],
    )


def rework_rate(runs: Iterable[RunLike], now: datetime) -> Measured:
    opened = [
        r for r in runs
        if r.pr_url and not r.dry_run and not r.skipped and now - r.completed_at <= WINDOW
    ]  # fmt: skip
    if len(opened) < MIN_SAMPLES:
        return _short(len(opened))
    reworked = [r for r in opened if r.review_round >= 1]
    return Measured(
        round(100 * len(reworked) / len(opened), 1),
        len(opened),
        evidence=tuple(r.pr_url or "" for r in reworked[:5]),
    )
