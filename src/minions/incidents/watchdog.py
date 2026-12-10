"""Watching the watcher (openspec self-healing-ops D1b).

The incident sweep runs inside the dispatcher, so a dispatcher that stops
running stops the sweep too, and nothing would say so. This module has two
halves:

* ``record_heartbeat`` — the sweep writes its ``ops_heartbeats`` row after
  every run, failed runs included.
* ``run_watchdog`` — an hourly cron on a different runner (the org repo)
  reads that row and the job queue, and emails the operator when the sweep
  hasn't run cleanly for ``STALE`` or a job has sat due and unclaimed for
  ``STALE``. One email when the outage starts, one when it ends: the open
  outage is kept on the watchdog's own row, keyed by when it started.

``python -m minions.incidents.watchdog`` runs it without the CLI, so the
cron can install the bare minimum (psycopg, pydantic) instead of the crews.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

logger = logging.getLogger(__name__)

SWEEP = "incident_sweep"
WATCHDOG = "watchdog"
STALE = timedelta(minutes=30)
MAX_ERROR = 500

Notify = Callable[[str, str], None]
Event = Literal["started", "ended"]


@dataclass(frozen=True)
class Health:
    """What the watchdog reads. ``None`` times mean never seen."""

    sweep_last_run: datetime | None
    sweep_last_ok: datetime | None
    sweep_error: str | None
    oldest_unclaimed: datetime | None  # run_at of the oldest due, pending job
    unclaimed_count: int


@dataclass(frozen=True)
class Outage:
    started_at: datetime
    reason: str


def problems(h: Health, now: datetime) -> list[str]:
    """Plain-language reasons the platform looks unwatched; empty when fine."""
    found: list[str] = []
    if h.sweep_last_run is None:
        found.append("the incident sweep has never recorded a run")
    elif h.sweep_last_ok is None or now - h.sweep_last_ok > STALE:
        since = _ago(now, h.sweep_last_ok) if h.sweep_last_ok else "ever"
        if now - h.sweep_last_run > STALE:
            found.append(
                f"the incident sweep hasn't run for {_ago(now, h.sweep_last_run)}: "
                "the dispatcher may have stopped"
            )
        else:
            detail = f": {h.sweep_error}" if h.sweep_error else ""
            found.append(f"the incident sweep runs but hasn't succeeded for {since}{detail}")
    if h.oldest_unclaimed is not None and now - h.oldest_unclaimed > STALE:
        found.append(
            f"{h.unclaimed_count} due job(s) unclaimed, the oldest for "
            f"{_ago(now, h.oldest_unclaimed)}: no worker is draining the queue"
        )
    return found


def step(
    open_outage: Outage | None, found: list[str], now: datetime
) -> tuple[Outage | None, Event | None]:
    """The outage after this check, and the email it calls for, if any."""
    if found and open_outage is None:
        return Outage(started_at=now, reason="; ".join(found)), "started"
    if found and open_outage is not None:
        return open_outage, None
    if open_outage is not None:
        return None, "ended"
    return None, None


def compose(event: Event, outage: Outage, now: datetime, found: list[str]) -> tuple[str, str]:
    """Operator-only email. Names no tenant: the reasons are platform-wide."""
    if event == "started":
        subject = "[minions] Ops watchdog: background work has stopped"
        lines = [
            "The hourly ops watchdog found a problem with the platform's own background work:",
            "",
            *[f"- {p}" for p in found],
            "",
            "Look at the 'Job runner (tenant control plane)' workflow in the product repo,",
            "and at /admin/incidents. You'll get one more email when this clears.",
        ]
    else:
        subject = "[minions] Ops watchdog: background work is running again"
        lines = [
            f"The outage that started {outage.started_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC "
            "has cleared "
            f"after {_ago(now, outage.started_at)}.",
            "",
            f"It was: {outage.reason}",
        ]
    return subject, "\n".join(lines) + "\n"


def run_watchdog(
    health: Health,
    open_outage: Outage | None,
    now: datetime,
    notify: Notify,
    save: Callable[[Outage | None], None],
) -> Event | None:
    """One check. Saves the new outage only after its email went out, so a
    failed send is retried next hour instead of being lost."""
    found = problems(health, now)
    new, event = step(open_outage, found, now)
    if event is not None:
        subject, body = compose(event, new or open_outage, now, found)  # type: ignore[arg-type]
        notify(subject, body)
    if event is not None or new != open_outage:
        save(new)
    return event


def _ago(now: datetime, then: datetime) -> str:
    minutes = int((now - then).total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} min"
    hours = minutes // 60
    return f"{hours} h" if hours < 48 else f"{hours // 24} days"


# --- Postgres -------------------------------------------------------------


def record_heartbeat(component: str, now: datetime, error: str | None = None) -> None:
    """Upsert a component's heartbeat. ``error=None`` marks a clean run."""
    from minions.db.connection import connect

    # Operator-only (the founder's page and email), so not redacted: the
    # detail is what makes it useful.
    text = error[:MAX_ERROR] if error else None
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ops_heartbeats (component, last_run_at, last_ok_at, last_error)
            VALUES (%(c)s, %(now)s, CASE WHEN %(err)s::text IS NULL THEN %(now)s END, %(err)s)
            ON CONFLICT (component) DO UPDATE SET
                last_run_at = EXCLUDED.last_run_at,
                last_ok_at  = COALESCE(EXCLUDED.last_ok_at, ops_heartbeats.last_ok_at),
                last_error  = EXCLUDED.last_error,
                updated_at  = NOW()
            """,
            {"c": component, "now": now, "err": text},
        )


def read_health(now: datetime) -> tuple[Health, Outage | None]:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT component, last_run_at, last_ok_at, last_error, outage_started_at, "
            "outage_reason FROM ops_heartbeats WHERE component = ANY(%s)",
            ([SWEEP, WATCHDOG],),
        )
        rows = {r[0]: r for r in cur.fetchall()}
        # tenant-scoping: allow-global — platform health, read by the founder's watchdog.
        cur.execute(
            "SELECT MIN(run_at), COUNT(*) FROM jobs WHERE status = 'pending' AND run_at <= %s",
            (now,),
        )
        due = cur.fetchone()
    sweep = rows.get(SWEEP)
    health = Health(
        sweep_last_run=sweep[1] if sweep else None,
        sweep_last_ok=sweep[2] if sweep else None,
        sweep_error=sweep[3] if sweep else None,
        oldest_unclaimed=due[0] if due else None,
        unclaimed_count=int(due[1]) if due else 0,
    )
    mine = rows.get(WATCHDOG)
    outage = Outage(started_at=mine[4], reason=mine[5] or "") if mine and mine[4] else None
    return health, outage


def save_outage(now: datetime, outage: Outage | None) -> None:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ops_heartbeats
                (component, last_run_at, last_ok_at, outage_started_at, outage_reason)
            VALUES (%(c)s, %(now)s, %(now)s, %(start)s, %(reason)s)
            ON CONFLICT (component) DO UPDATE SET
                last_run_at       = EXCLUDED.last_run_at,
                last_ok_at        = EXCLUDED.last_ok_at,
                outage_started_at = EXCLUDED.outage_started_at,
                outage_reason     = EXCLUDED.outage_reason,
                updated_at        = NOW()
            """,
            {
                "c": WATCHDOG,
                "now": now,
                "start": outage.started_at if outage else None,
                "reason": outage.reason if outage else None,
            },
        )


def check(now: datetime, notify: Notify) -> tuple[list[str], Event | None]:
    """Read, decide, email, save. The watchdog's own heartbeat is written
    every run, so /admin/incidents shows when it last looked."""
    health, outage = read_health(now)
    saved = False

    def _save(new: Outage | None) -> None:
        nonlocal saved
        save_outage(now, new)
        saved = True

    event = run_watchdog(health, outage, now, notify, _save)
    if not saved:
        save_outage(now, outage)
    return problems(health, now), event


class NotConfiguredError(RuntimeError):
    """Gmail was asked for but can't send: the check must not run silently."""


def operator_notify() -> Notify:
    """Email the operator via Gmail when ``MINIONS_NOTIFIER=gmail``, else
    write to stdout (local runs).

    Raises ``NotConfiguredError`` when Gmail is asked for without an address
    or app password: a watchdog that records an outage nobody was told about
    is worse than a failed run, which GitHub reports itself. Kept free of the
    CLI's imports so the cron stays light."""
    from minions.notify.operator import operator_email
    from minions.secrets import SecretNotFound, get_secret

    if os.environ.get("MINIONS_NOTIFIER", "console").lower() == "gmail":
        try:
            password = get_secret("gmail-app-password")
        except SecretNotFound:
            password = ""
        address = operator_email()
        if password and address:
            from minions.notify.gmail import GmailNotifier

            gmail = GmailNotifier(smtp_user=address, smtp_password=password)
            return lambda subject, body: gmail.notify_text(subject=subject, body=body)
        missing = "app password" if address else "MINIONS_OWNER_EMAIL (portfolio owner is unset)"
        raise NotConfiguredError(f"MINIONS_NOTIFIER=gmail but no {missing}")

    def _stdout(subject: str, body: str) -> None:
        sys.stdout.write(f"{subject}\n\n{body}")

    return _stdout


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    now = datetime.now(tz=UTC)
    try:
        notify = operator_notify()
    except NotConfiguredError as e:
        sys.stderr.write(f"ops watchdog can't email the operator: {e}\n")
        return 2
    found, event = check(now, notify)
    sys.stdout.write(
        f"ops watchdog: {'; '.join(found) if found else 'all clear'}"
        f"{f' (emailed: outage {event})' if event else ''}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
