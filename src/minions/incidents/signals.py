"""The three incident signals, read from job rows (self-healing-ops D1).

Pure: rows in, findings out. No I/O, no LLM.

- **Repeating failure:** one ``(tenant, project, kind)`` failed 3 attempts in
  a row with the same signature, or had 3 dead jobs with one signature in
  24 h.
- **Stalled ritual:** a project's scrum or weekly planning has not succeeded
  within twice its cadence while its jobs keep running and failing.
- **Spreading failure:** one signature failing for 2 or more tenants within
  an hour makes every finding for it ``critical``.

A success resets a series. Benign skips ("skipped: proposal pending") are
successes: a handler that hits a real fault raises (#270), so outcome text
is never parsed.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from minions.incidents.models import Severity
from minions.incidents.signature import Signature, signature

REPEAT_THRESHOLD = 3
DEAD_WINDOW = timedelta(hours=24)
SPREAD_WINDOW = timedelta(hours=1)
RITUAL_KINDS = ("scrum", "weekly_planning")
HIGH_KINDS = frozenset({"pr_sync", "execute_approved", "weekly_planning"})


@dataclass(frozen=True)
class JobRow:
    id: str
    tenant_id: str
    project: str | None
    kind: str
    status: str  # pending | running | succeeded | dead
    attempts: int
    last_error: str | None
    at: datetime  # when it last finished or was last tried


@dataclass(frozen=True)
class Finding:
    signal: Literal["repeating", "stalled"]
    sig: Signature
    tenant_id: str
    project: str
    kind: str
    severity: Severity
    job_ids: tuple[str, ...]
    sample_error: str
    first_seen: datetime
    last_seen: datetime


# (tenant, project) -> {"scrum": hours, "weekly_planning": hours}
Cadences = dict[tuple[str, str], dict[str, int]]


def _failures(row: JobRow) -> int:
    """Failed attempts a row stands for. A pending row with an error is
    waiting for its retry."""
    if row.status == "dead":
        return max(row.attempts, 1)
    if row.status == "pending" and row.attempts > 0 and row.last_error:
        return row.attempts
    return 0


def _severity(kind: str) -> Severity:
    return "high" if kind in HIGH_KINDS else "medium"


def detect(rows: list[JobRow], now: datetime, cadences: Cadences | None = None) -> list[Finding]:
    series: dict[tuple[str, str, str], list[JobRow]] = defaultdict(list)
    for r in rows:
        series[(r.tenant_id, r.project or "", r.kind)].append(r)

    findings: list[Finding] = []
    for (tenant, project, kind), group in series.items():
        group.sort(key=lambda r: r.at)
        found = _repeating(tenant, project, kind, group, now)
        if found is None and kind in RITUAL_KINDS:
            hours = (cadences or {}).get((tenant, project), {}).get(kind)
            if hours:
                found = _stalled(tenant, project, kind, group, now, hours)
        if found is not None:
            findings.append(found)
    return _spread(findings)


def _repeating(
    tenant: str, project: str, kind: str, group: list[JobRow], now: datetime
) -> Finding | None:
    # Consecutive failures from the newest row back, same signature only.
    streak: list[JobRow] = []
    count = 0
    head: Signature | None = None
    for r in reversed(group):
        if r.status == "running":
            continue
        n = _failures(r)
        if n == 0:
            break
        sig = signature(kind, r.last_error)
        if head is None:
            head = sig
        elif sig.hash != head.hash:
            break
        streak.append(r)
        count += n
    if head is not None and count >= REPEAT_THRESHOLD:
        return _finding("repeating", head, tenant, project, kind, streak)

    # Or 3 dead jobs with one signature in the last 24 h, successes between.
    dead: dict[str, list[JobRow]] = defaultdict(list)
    for r in group:
        if r.status == "dead" and now - r.at <= DEAD_WINDOW:
            dead[signature(kind, r.last_error).hash].append(r)
    for same in dead.values():
        if len(same) >= REPEAT_THRESHOLD:
            sig = signature(kind, same[-1].last_error)
            return _finding("repeating", sig, tenant, project, kind, same)
    return None


def _stalled(
    tenant: str, project: str, kind: str, group: list[JobRow], now: datetime, hours: int
) -> Finding | None:
    window = [r for r in group if now - r.at <= timedelta(hours=2 * hours)]
    if any(r.status == "succeeded" for r in window):
        return None
    failed = [r for r in window if _failures(r) > 0]
    if len(failed) < 2:
        return None
    sig = signature(kind, f"{kind} has not succeeded in {2 * hours} hours")
    return _finding("stalled", sig, tenant, project, kind, failed)


def _finding(
    signal: Literal["repeating", "stalled"],
    sig: Signature,
    tenant: str,
    project: str,
    kind: str,
    rows: list[JobRow],
) -> Finding:
    ordered = sorted(rows, key=lambda r: r.at)
    return Finding(
        signal=signal,
        sig=sig,
        tenant_id=tenant,
        project=project,
        kind=kind,
        severity=_severity(kind),
        job_ids=tuple(r.id for r in ordered),
        sample_error=(ordered[-1].last_error or "")[:2000],
        first_seen=ordered[0].at,
        last_seen=ordered[-1].at,
    )


def _spread(findings: list[Finding]) -> list[Finding]:
    by_sig: dict[str, list[Finding]] = defaultdict(list)
    for f in findings:
        by_sig[f.sig.hash].append(f)
    out: list[Finding] = []
    for group in by_sig.values():
        tenants = {f.tenant_id for f in group}
        recent = max(f.last_seen for f in group)
        close = {f.tenant_id for f in group if recent - f.last_seen <= SPREAD_WINDOW}
        spreading = len(tenants) >= 2 and len(close) >= 2
        for f in group:
            out.append(_with_severity(f, "critical") if spreading else f)
    return out


def _with_severity(f: Finding, severity: Severity) -> Finding:
    from dataclasses import replace

    return replace(f, severity=severity)
