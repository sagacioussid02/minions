"""Site alert state and the owner email (#262, openspec tenant-site-sentry D5).

After every probe the worker feeds the result into :func:`step`, a pure state
machine, and :func:`update_alert` stores the new state, sends at most one
email and writes the activity row.

- The alert **opens** after 2 failing probes in a row and the owner gets one
  "down" email. Nothing more is sent while it stays open.
- It **closes** after 2 passing probes in a row with one "all clear".
- **Flapping grace:** a reopen within 30 minutes of the last all clear sends
  nothing at once. If the site is still down 30 minutes after the reopen,
  one "down again" email goes out. The email is deferred, never dropped.
  An alert that closes before its email was due closes silently and keeps
  the earlier all-clear time, so a site that keeps flapping runs out of
  grace instead of staying silent forever.
- A failed send writes a ``notification_failed`` row and never fails the
  job: the email is retried on the next probe while the alert stays open.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from minions.activity import ActivityEntry, Event
from minions.scheduled.site_sentry import SiteSentryOutcome

logger = logging.getLogger(__name__)

OPEN_AFTER = 2
CLOSE_AFTER = 2
GRACE = timedelta(minutes=30)

Notice = Literal["down", "down_again", "recovered"]


@dataclass(frozen=True)
class AlertState:
    state: Literal["ok", "open"] = "ok"
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    opened_at: datetime | None = None
    notified_open: bool = False
    cleared_at: datetime | None = None
    last_notified_at: datetime | None = None


@dataclass(frozen=True)
class Transition:
    """What one probe did: the new state, the email due now (if any), and
    the activity event for an open or a close (if any)."""

    state: AlertState
    notice: Notice | None
    event: Event | None


def step(s: AlertState, ok: bool, now: datetime) -> Transition:
    """Advance the alert by one probe result. Pure: no I/O."""
    if ok:
        s = replace(s, consecutive_successes=s.consecutive_successes + 1, consecutive_failures=0)
        if s.state == "open" and s.consecutive_successes >= CLOSE_AFTER:
            told = s.notified_open
            closed = replace(
                s,
                state="ok",
                notified_open=False,
                # Silent close: keep the last all clear the owner actually got.
                cleared_at=now if told else s.cleared_at,
            )
            return Transition(closed, "recovered" if told else None, "site_recovered")
        return Transition(s, None, None)

    s = replace(s, consecutive_failures=s.consecutive_failures + 1, consecutive_successes=0)
    if s.state == "ok":
        if s.consecutive_failures < OPEN_AFTER:
            return Transition(s, None, None)
        in_grace = s.cleared_at is not None and now - s.cleared_at < GRACE
        opened = replace(s, state="open", opened_at=now, notified_open=False)
        return Transition(opened, None if in_grace else "down", "site_down")

    # Still open. The only email left to send is one that hasn't gone out:
    # a "down" whose send failed (retry now), or a grace reopen's deferred
    # "down again" once it has been open 30 minutes.
    if s.notified_open or s.opened_at is None:
        return Transition(s, None, None)
    reopened = s.cleared_at is not None and s.opened_at - s.cleared_at < GRACE
    if not reopened:
        return Transition(s, "down", None)
    if now - s.opened_at >= GRACE:
        return Transition(s, "down_again", None)
    return Transition(s, None, None)


# ---- the email -----------------------------------------------------------------


def compose(
    notice: Notice, project: str, url: str, outcome: SiteSentryOutcome, s: AlertState
) -> tuple[str, str]:
    """Subject and plain-text body, in the owner's terms."""
    failing = [x for x in outcome.samples if not x.ok]
    lines = [f"  {x.check_path}: {x.error or f'HTTP {x.status_code}'}" for x in failing[:5]] or [
        "  (no detail)"
    ]
    if notice == "recovered":
        since = _ago(s.opened_at) if s.opened_at else None
        return (
            f"{project} is back up",
            f"{url} is responding again"
            + (f" (it went down {since})" if since else "")
            + ".\n\nNo action needed. Minions keeps checking it every 10 minutes.\n",
        )
    again = notice == "down_again"
    subject = f"{project} is down again" if again else f"{project} is down"
    body = (
        f"{url} failed two checks in a row"
        + (", and it's still down 30 minutes after it went down again" if again else "")
        + ".\n\nWhat failed:\n"
        + "\n".join(lines)
        + "\n\nMinions checks it every 10 minutes and will email you once when it's back."
        " See it in HQ: Sentry.\n"
    )
    return subject, body


def _ago(t: datetime) -> str:
    return t.astimezone(UTC).strftime("at %H:%M UTC on %b %d")


# ---- applying it ---------------------------------------------------------------

LoadState = Callable[[UUID, str], AlertState | None]
SaveState = Callable[[UUID, str, AlertState, datetime], None]
Send = Callable[[str, str], None]
RecordActivity = Callable[[ActivityEntry], None]


def update_alert(
    tenant_id: UUID,
    project: str,
    url: str,
    outcome: SiteSentryOutcome,
    now: datetime,
    *,
    load: LoadState,
    save: SaveState,
    send: Send,
    record: RecordActivity,
) -> str | None:
    """Apply one probe to the project's alert. Returns a note for the job's
    outcome line when something happened, else None. Never raises for a
    notifier problem."""
    ok = all(x.ok for x in outcome.samples)
    before = load(tenant_id, project) or AlertState()
    t = step(before, ok, now)
    state = t.state
    notes: list[str] = []

    if t.event is not None:
        failing = [x for x in outcome.samples if not x.ok]
        record(
            _entry(
                tenant_id,
                project,
                t.event,
                now,
                error=(failing[0].error or f"HTTP {failing[0].status_code}") if failing else None,
                extra={"url": url, "emailed": t.notice is not None},
            )
        )
        notes.append("alert opened" if t.event == "site_down" else "alert closed")

    if t.notice is not None:
        subject, body = compose(t.notice, project, url, outcome, state)
        try:
            send(subject, body)
        except Exception as e:  # noqa: BLE001 - a notifier problem never fails the job
            logger.warning("site alert email for %s/%s failed: %s", tenant_id, project, e)
            record(
                _entry(
                    tenant_id,
                    project,
                    "notification_failed",
                    now,
                    error=str(e)[:500],
                    extra={"alert": t.notice, "url": url},
                )
            )
            notes.append(f"owner email FAILED: {e}")
            # A failed down email stays due: the next probe tries again.
            if t.notice != "recovered":
                state = replace(state, notified_open=False)
        else:
            state = replace(state, last_notified_at=now)
            if t.notice != "recovered":
                state = replace(state, notified_open=True)
            notes.append(f"emailed the owner ({t.notice.replace('_', ' ')})")

    save(tenant_id, project, state, now)
    return "; ".join(notes) or None


def _entry(
    tenant_id: UUID,
    project: str,
    event: Event,
    now: datetime,
    *,
    error: str | None,
    extra: dict[str, object],
) -> ActivityEntry:
    return ActivityEntry(
        timestamp=now,
        event=event,
        run_id=f"site-{project}-{now.isoformat()}",
        crew="site_sentry",
        project=project,
        decision_id="",
        agents=(),
        error=error,
        tenant_id=str(tenant_id),
        extra=dict(extra),
    )


# ---- production wiring ---------------------------------------------------------


def load_alert_state(tenant_id: UUID, project: str) -> AlertState | None:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT state, consecutive_failures, consecutive_successes, opened_at,
                   notified_open, cleared_at, last_notified_at
            FROM site_alerts
            WHERE tenant_id = %s AND project = %s
            """,
            (str(tenant_id), project),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return AlertState(
        state="open" if row[0] == "open" else "ok",
        consecutive_failures=int(row[1]),
        consecutive_successes=int(row[2]),
        opened_at=row[3],
        notified_open=bool(row[4]),
        cleared_at=row[5],
        last_notified_at=row[6],
    )


def save_alert_state(tenant_id: UUID, project: str, s: AlertState, now: datetime) -> None:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO site_alerts
                (tenant_id, project, state, consecutive_failures, consecutive_successes,
                 opened_at, notified_open, cleared_at, last_notified_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id, project) DO UPDATE SET
                state = EXCLUDED.state,
                consecutive_failures = EXCLUDED.consecutive_failures,
                consecutive_successes = EXCLUDED.consecutive_successes,
                opened_at = EXCLUDED.opened_at,
                notified_open = EXCLUDED.notified_open,
                cleared_at = EXCLUDED.cleared_at,
                last_notified_at = EXCLUDED.last_notified_at,
                updated_at = EXCLUDED.updated_at
            """,
            (
                str(tenant_id),
                project,
                s.state,
                s.consecutive_failures,
                s.consecutive_successes,
                s.opened_at,
                s.notified_open,
                s.cleared_at,
                s.last_notified_at,
                now,
            ),
        )


def mark_open_after_deploy(
    tenant_id: UUID,
    project: str,
    now: datetime,
    *,
    emailed: bool,
    load: LoadState,
    save: SaveState,
) -> None:
    """A deploy check failed 3 times (Chunk 4): the alert is open, and if
    the owner got the deploy email it counts as the "down" email, so the
    next 10-minute tick doesn't send a second one about the same outage."""
    s = load(tenant_id, project) or AlertState()
    if s.state == "open":
        s = replace(s, notified_open=s.notified_open or emailed)
    else:
        s = replace(
            s,
            state="open",
            opened_at=now,
            notified_open=emailed,
            consecutive_successes=0,
        )
    s = replace(
        s,
        consecutive_failures=max(s.consecutive_failures, OPEN_AFTER),
        last_notified_at=now if emailed else s.last_notified_at,
    )
    save(tenant_id, project, s, now)
