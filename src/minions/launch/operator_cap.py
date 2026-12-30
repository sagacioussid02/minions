"""The operator's cohort-wide daily cap (always-busy-crew task 7b).

Per-project budgets do not bound the operator's own cost across a cohort:
launch cadence multiplies LLM calls and GitHub Actions minutes by the number of
projects in launch. Two thresholds cover all of them for one UTC day:

* ``MINIONS_OPERATOR_DAILY_CAP_USD``: LLM spend by launch projects.
* ``MINIONS_OPERATOR_DAILY_ACTIONS_MINUTES``: Actions minutes the worker spent
  on launch projects' jobs.

At least one threshold must be set to a positive, finite number. If neither
is set, or a set value is not a positive finite number, launch work holds
(fails closed) and the status says why — an unset or misconfigured cap never
silently means "unlimited". When either threshold is reached, launch spend
and autonomy pause everywhere until the next UTC day or until the operator
raises it. A project that is not in launch is never paused by this:
``budget.evaluate`` only consults it for launch projects. If a threshold is
set but the day's total cannot be read, launch holds rather than guess, and
the reason says that.

Actions minutes are an estimate, and labelled as one: the worker records how
long each job ran and which Actions run hosted it, so a run's minutes are its
jobs' seconds added up and rounded up to a whole minute, summed over the day's
runs. It cannot see time the run spent outside a job.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

USD_ENV = "MINIONS_OPERATOR_DAILY_CAP_USD"
MINUTES_ENV = "MINIONS_OPERATOR_DAILY_ACTIONS_MINUTES"
CACHE_SECONDS = 60.0


class CapConfigError(ValueError):
    """A cap env var is set but is not a positive, finite number."""


def _cap_problem(name: str, value: float) -> str | None:
    """Why ``value`` cannot be a cap, or None if it can."""
    if not math.isfinite(value):
        return f"{name} must be a finite number, got {value!r}"
    if value <= 0:
        return f"{name} must be positive, got {value!r}"
    return None


def _parse(name: str, raw: str | None) -> float | None:
    """One cap value: None when unset/blank, else a positive finite number.

    A set-but-invalid value raises :class:`CapConfigError` instead of being
    silently treated as "no cap" — that silent path disabled the cap.
    """
    if raw is None or not raw.strip():
        return None
    try:
        n = float(raw.strip())
    except ValueError:
        raise CapConfigError(f"{name}={raw!r} is not a number") from None
    if problem := _cap_problem(name, n):
        raise CapConfigError(problem)
    return n


def caps(env: Mapping[str, str] | None = None) -> tuple[float | None, float | None]:
    """``(usd_cap, actions_minutes_cap)``; None where not set.

    Raises :class:`CapConfigError` where a value is set but invalid
    (not a number, not positive, or not finite — ``inf``/``nan`` included).
    """
    e = env if env is not None else os.environ
    return _parse(USD_ENV, e.get(USD_ENV)), _parse(MINUTES_ENV, e.get(MINUTES_ENV))


def _config_error_status(day: str, problem: str) -> CapStatus:
    """A fail-closed status for an unset or misconfigured cap."""
    s = CapStatus(day=day, usd_cap=None, minutes_cap=None, config_error=problem)
    s.reasons.append(f"the operator daily cap is not enforceable ({problem}), so launch work holds")
    return s


def day_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class DayTotals:
    llm_usd: float
    actions_minutes: int


@dataclass
class CapStatus:
    day: str
    usd_cap: float | None
    minutes_cap: float | None
    llm_usd: float | None = None
    actions_minutes: int | None = None
    error: str | None = None
    config_error: str | None = None
    reasons: list[str] = field(default_factory=list)

    @property
    def enforced(self) -> bool:
        return (
            self.usd_cap is not None
            or self.minutes_cap is not None
            or self.config_error is not None
        )

    @property
    def reached(self) -> bool:
        return bool(self.reasons)

    def line(self) -> str:
        if self.config_error is not None:
            return f"{self.day}: no enforceable operator daily cap ({self.config_error}); launch work paused"
        if not self.enforced:
            return "no operator daily cap set"
        parts = []
        if self.usd_cap is not None:
            used = "unread" if self.llm_usd is None else f"${self.llm_usd:.2f}"
            parts.append(f"LLM {used} of ${self.usd_cap:.2f}")
        if self.minutes_cap is not None:
            used = "unread" if self.actions_minutes is None else f"{self.actions_minutes} min"
            parts.append(f"Actions {used} of {self.minutes_cap:.0f} min (estimate)")
        state = "REACHED: launch work paused" if self.reached else "under the cap"
        return f"{self.day}: " + "; ".join(parts) + f" ({state})"


def evaluate_cap(
    totals: DayTotals | None,
    *,
    day: str,
    usd_cap: float | None,
    minutes_cap: float | None,
    error: str | None = None,
) -> CapStatus:
    s = CapStatus(day=day, usd_cap=usd_cap, minutes_cap=minutes_cap, error=error)
    for name, cap in ((USD_ENV, usd_cap), (MINUTES_ENV, minutes_cap)):
        if cap is not None and (problem := _cap_problem(name, cap)):
            return _config_error_status(day, problem)
    if usd_cap is None and minutes_cap is None:
        return _config_error_status(
            day, f"no operator daily cap set ({USD_ENV} / {MINUTES_ENV} are both unset)"
        )
    if totals is None:
        s.reasons.append("the operator's daily total could not be read, so launch work holds")
        return s
    s.llm_usd = totals.llm_usd
    s.actions_minutes = totals.actions_minutes
    if usd_cap is not None and totals.llm_usd >= usd_cap:
        s.reasons.append(
            f"the operator's ${usd_cap:.2f} daily LLM cap is reached (${totals.llm_usd:.2f} today)"
        )
    if minutes_cap is not None and totals.actions_minutes >= minutes_cap:
        s.reasons.append(
            f"the operator's {minutes_cap:.0f}-minute daily Actions cap is reached "
            f"({totals.actions_minutes} min today, estimated)"
        )
    return s


def actions_minutes_from_jobs(rows: list[tuple[str, float]]) -> int:
    """``rows`` are ``(actions_run_id, job_seconds)``. A run's minutes are its
    jobs' seconds added up and rounded up; the day's are the runs' summed."""
    per_run: dict[str, float] = {}
    for run_id, secs in rows:
        per_run[run_id] = per_run.get(run_id, 0.0) + max(secs, 0.0)
    return sum(max(1, math.ceil(s / 60.0)) for s in per_run.values())


def read_day_totals(since: datetime) -> DayTotals:
    """The cohort's totals since ``since`` from Postgres. SELECT only, across
    tenants, for launch-eligible projects."""
    from minions.db.connection import connect, unscoped

    launch_projects = (
        "JOIN tenant_projects p ON p.tenant_id = {t}.tenant_id "
        "AND COALESCE(p.manifest_json->>'name', p.project) = {t}.project "
        "AND p.manifest_json->>'launch_eligible' = 'true'"
    )
    from minions.budget_holds.committed import (
        LIVE_SQL,
        admission_cost_sql,
        admission_effective_sql,
        held_sql,
    )

    with unscoped(), connect() as conn, conn.cursor() as cur:
        # The one budget-check rule (budget_holds.committed): effective spend
        # (a superseded estimate never counts, as in budget.evaluate) plus
        # what launch projects' live budget holds keep.
        cur.execute(
            f"SELECT COALESCE(SUM({admission_cost_sql('c')}), 0) FROM cost_log c "
            + launch_projects.format(t="c")
            + f" WHERE c.ts >= %s AND {admission_effective_sql('c')}",
            (since,),
        )
        first = cur.fetchone()
        usd = float(first[0] or 0.0) if first else 0.0
        # Until migration 0067 has run there is no table and so no holds.
        cur.execute("SELECT to_regclass('budget_holds') IS NOT NULL")
        has_holds = cur.fetchone()
        if has_holds and has_holds[0]:
            cur.execute(
                f"SELECT COALESCE(SUM({held_sql('h')}), 0) FROM budget_holds h "
                + launch_projects.format(t="h")
                + f" WHERE h.{LIVE_SQL}"
            )
            held = cur.fetchone()
            usd += float(held[0] or 0.0) if held else 0.0
        cur.execute(
            "SELECT a.payload->>'actions_run_id', "
            "COALESCE((a.payload->>'duration_seconds')::float, 0) FROM activity_log a "
            + launch_projects.format(t="a")
            + " WHERE a.ts >= %s AND a.event IN ('job_succeeded','job_retrying','job_dead') "
            "AND a.payload->>'actions_run_id' IS NOT NULL",
            (since,),
        )
        jobs = [(str(r[0]), float(r[1])) for r in cur.fetchall()]
    return DayTotals(llm_usd=usd, actions_minutes=actions_minutes_from_jobs(jobs))


_cache: dict[str, Any] = {"at": 0.0, "key": None, "status": None}


def status(
    now: datetime | None = None,
    *,
    reader: Callable[[datetime], DayTotals] | None = None,
    env: Mapping[str, str] | None = None,
    use_cache: bool = True,
) -> CapStatus:
    """Today's status. Cached for a minute per process, because every budget
    check on a launch project asks. Display paths may use the cache; the
    enforcement path (:func:`pause_reason`) never does."""
    now = now or datetime.now(tz=UTC)
    start = day_start(now)
    day = start.date().isoformat()
    try:
        usd_cap, minutes_cap = caps(env)
    except CapConfigError as e:
        return _config_error_status(day, str(e))
    key = (day, usd_cap, minutes_cap)
    if use_cache and _cache["key"] == key and time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return _cache["status"]  # type: ignore[no-any-return]
    if usd_cap is None and minutes_cap is None:
        result = evaluate_cap(None, day=day, usd_cap=None, minutes_cap=None)
    else:
        try:
            result = evaluate_cap(
                (reader or read_day_totals)(start),
                day=day,
                usd_cap=usd_cap,
                minutes_cap=minutes_cap,
            )
        except Exception as e:  # noqa: BLE001 - unreadable holds launch work, loudly
            result = evaluate_cap(
                None, day=day, usd_cap=usd_cap, minutes_cap=minutes_cap, error=f"{type(e).__name__}"
            )
    if use_cache:
        _cache.update(at=time.monotonic(), key=key, status=result)
    return result


def pause_reason(
    now: datetime | None = None,
    *,
    reader: Callable[[datetime], DayTotals] | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Why launch work is paused right now, or None.

    This is the enforcement path (budget evaluation, merge/dispatch gates),
    so it always reads fresh totals — never the minute-long display cache,
    which could let spend run past the cap for up to ``CACHE_SECONDS``.
    """
    s = status(now, reader=reader, env=env, use_cache=False)
    return "; ".join(s.reasons) if s.reached else None


EVENT = "operator_cap_reached"


def announce(
    s: CapStatus,
    *,
    read: Callable[[], list[Any]] | None = None,
    write: Callable[[Any], None] | None = None,
    send: Callable[[str, str], None] | None = None,
    now: datetime | None = None,
) -> bool:
    """Tell the operator once per UTC day that the cap is reached.

    Writes one ``operator_cap_reached`` event on the operator's own feed (no
    tenant) and tries to email once. The event records whether the email
    went; if the email cannot be sent the feed event still stands, and says so.
    Returns True when it wrote the event.
    """
    if not s.reached:
        return False
    from minions import activity

    run_id = f"operator-cap-{s.day}"
    existing = read() if read is not None else activity.read_events([EVENT], tenant_id=None)
    if any(getattr(e, "run_id", None) == run_id for e in existing):
        return False

    subject = f"[minions] Operator daily cap reached ({s.day})"
    body = (
        "Launch work is paused for every tenant in launch until the next UTC day, "
        "or until you raise the cap. Tenants' non-launch work is not paused.\n\n"
        + "\n".join(s.reasons)
        + "\n\n"
        + s.line()
    )
    emailed = False
    try:
        if send is None:
            from minions.incidents.watchdog import operator_notify

            send = operator_notify()
        send(subject, body)
        emailed = True
    except Exception:  # noqa: BLE001 - the feed event below still stands
        emailed = False
    entry = activity.ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event=EVENT,  # type: ignore[arg-type]
        run_id=run_id,
        crew="launch",
        project="",
        decision_id="",
        agents=(),
        tenant_id=None,
        extra={
            "day": s.day,
            "llm_usd": s.llm_usd,
            "actions_minutes": s.actions_minutes,
            "reasons": list(s.reasons),
            "emailed": emailed,
            "summary": "; ".join(s.reasons),
        },
    )
    (write or activity.append)(entry)
    return True
