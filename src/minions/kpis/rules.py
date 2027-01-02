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
COUNTED_CONCLUSIONS = _PASSED | _FAILED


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


def parse_time(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _ci_runs(runs: Iterable[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    out = []
    for r in runs:
        at = parse_time(str(r.get("created_at") or ""))
        if at is None or now - at > WINDOW or r.get("status") != "completed":
            continue
        if str(r.get("conclusion")) in _PASSED | _FAILED:
            out.append(r)
    return out


def ci_pass_rate_of(done: list[dict[str, Any]], min_samples: int = MIN_SAMPLES) -> Measured | None:
    """The CI pass rate formula over already-selected completed runs; None
    under ``min_samples`` (the caller words the reason for its interval)."""
    if len(done) < min_samples:
        return None
    failed = [r for r in done if r["conclusion"] in _FAILED]
    return Measured(
        round(100 * (len(done) - len(failed)) / len(done), 1),
        len(done),
        evidence=tuple(str(r.get("html_url") or "") for r in failed[:5] if r.get("html_url")),
    )


def ci_minutes(done: Iterable[dict[str, Any]]) -> list[float]:
    minutes: list[float] = []
    for r in done:
        a, b = (
            parse_time(str(r.get("run_started_at") or "")),
            parse_time(str(r.get("updated_at") or "")),
        )
        if a is not None and b is not None and b >= a:
            minutes.append((b - a).total_seconds() / 60)
    return minutes


def ci_duration_of(minutes: list[float], min_samples: int = MIN_SAMPLES) -> Measured | None:
    if len(minutes) < min_samples:
        return None
    return Measured(round(statistics.median(minutes), 1), len(minutes))


def changes_with_tests_of(merged: list[RunLike], min_samples: int = MIN_SAMPLES) -> Measured | None:
    code = [r for r in merged if any(classify_path(p) == "code" for p in r.files_changed)]
    if len(code) < min_samples:
        return None
    with_tests = [r for r in code if any(classify_path(p) == "tests" for p in r.files_changed)]
    return Measured(
        round(100 * len(with_tests) / len(code), 1),
        len(code),
        evidence=tuple(r.pr_url or "" for r in code if r not in with_tests and r.pr_url)[:5],
    )


def code_changes(merged: Iterable[RunLike]) -> int:
    return sum(1 for r in merged if any(classify_path(p) == "code" for p in r.files_changed))


def rework_rate_of(opened: list[RunLike], min_samples: int = MIN_SAMPLES) -> Measured | None:
    if len(opened) < min_samples:
        return None
    reworked = [r for r in opened if r.review_round >= 1]
    return Measured(
        round(100 * len(reworked) / len(opened), 1),
        len(opened),
        evidence=tuple(r.pr_url or "" for r in reworked[:5]),
    )


def ci_pass_rate(runs: Iterable[dict[str, Any]], now: datetime) -> Measured:
    done = _ci_runs(runs, now)
    return ci_pass_rate_of(done) or _short(len(done))


def ci_duration(runs: Iterable[dict[str, Any]], now: datetime) -> Measured:
    minutes = ci_minutes(_ci_runs(runs, now))
    return ci_duration_of(minutes) or _short(len(minutes))


def _merged(runs: Iterable[RunLike], now: datetime) -> list[RunLike]:
    return [
        r for r in runs
        if r.pr_state == "merged" and r.merged_at is not None and now - r.merged_at <= WINDOW
    ]  # fmt: skip


def changes_with_tests(runs: Iterable[RunLike], now: datetime) -> Measured:
    merged = _merged(runs, now)
    return changes_with_tests_of(merged) or _short(code_changes(merged))


def rework_rate(runs: Iterable[RunLike], now: datetime) -> Measured:
    opened = [
        r for r in runs
        if r.pr_url and not r.dry_run and not r.skipped and now - r.completed_at <= WINDOW
    ]  # fmt: skip
    return rework_rate_of(opened) or _short(len(opened))
