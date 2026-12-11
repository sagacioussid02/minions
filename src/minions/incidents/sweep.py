"""The incident sweep: findings in, incident records out (self-healing-ops D1, D3).

Runs at the end of every ``minions worker --once``, outside any tenant
scope. For each finding it:

- adds it to the open incident that already has its signature, or
- links it to an open incident of the same tenant that started within 30
  minutes (one bug, two error messages: #269's pr_sync and scrum), or
- reopens a resolved incident as a regression (``critical`` after a fix,
  ``high`` after it merely stopped), or
- opens a new incident.

Then it resolves incidents whose failures stopped 24 hours ago.

It is idempotent: occurrences are the union of job ids, and nothing is saved,
emailed or logged unless something changed. The operator gets one email per
new incident, per regression, and per escalation to ``critical``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from minions.activity import ActivityEntry, Event
from minions.incidents.models import SEVERITY_RANK, Impact, Incident, worse
from minions.incidents.redaction import redact, redact_or_none
from minions.incidents.signals import Cadences, Finding, JobRow, detect
from minions.incidents.store import IncidentStore

if TYPE_CHECKING:
    from minions.incidents.issue import IssueTracker, PublishReport

logger = logging.getLogger(__name__)

LINK_WINDOW = timedelta(minutes=30)
RESOLVE_AFTER = timedelta(hours=24)
REGRESSION_LOOKBACK = timedelta(days=30)

KnownFor = Callable[[str], list[str]]
LessonFor = Callable[[UUID], str | None]
Notify = Callable[[str, str], None]
Record = Callable[[ActivityEntry], None]


@dataclass
class SweepReport:
    opened: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    regressed: list[str] = field(default_factory=list)
    resolved: list[str] = field(default_factory=list)
    escalated: list[str] = field(default_factory=list)
    issues: PublishReport | None = None
    lessons: list[UUID] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.opened or self.updated or self.regressed or self.resolved)


def run_incident_sweep(
    *,
    rows: list[JobRow],
    store: IncidentStore,
    now: datetime,
    cadences: Cadences | None = None,
    known_for: KnownFor = lambda _t: [],
    notify: Notify = lambda _s, _b: None,
    record: Record = lambda _e: None,
    lesson_for: LessonFor = lambda _id: None,
) -> SweepReport:
    report = SweepReport()
    incidents = store.list_recent(now - REGRESSION_LOOKBACK)
    severity_before = {str(i.id): i.severity for i in incidents}
    dirty: set[str] = set()
    events: dict[str, str] = {}  # incident id -> its new event this sweep

    for f in detect(rows, now, cadences):
        inc, event = _place(f, incidents, now, known_for)
        before = _fingerprint(inc) if event is None else None
        _merge(inc, f)
        key = str(inc.id)
        if event == "incident_opened":
            incidents.append(inc)
            report.opened.append(key)
        elif event == "incident_regressed":
            report.regressed.append(key)
        elif before == _fingerprint(inc):
            continue
        elif key not in events and key not in report.updated:
            report.updated.append(key)
        dirty.add(key)
        if event is not None:
            events[key] = event

    # Announce once per incident, after every finding is merged, so one
    # email covers everything this sweep linked to it.
    for inc in incidents:
        key = str(inc.id)
        news = events.get(key)
        was = severity_before.get(key)
        if (
            news is None
            and key in dirty
            and was is not None
            and inc.severity == "critical"
            and SEVERITY_RANK[was] < SEVERITY_RANK["critical"]
        ):
            news = "incident_escalated"
            report.escalated.append(key)
        if news is not None:
            _announce(inc, news, now, notify, record, lesson_for)

    for inc in incidents:
        if inc.status != "resolved" and now - inc.last_seen >= RESOLVE_AFTER:
            inc.status = "resolved"
            inc.resolved_at = now
            inc.resolution = "fixed" if inc.fix_pr else "stopped_occurring"
            dirty.add(str(inc.id))
            report.resolved.append(str(inc.id))
            record(_entry(inc, "incident_resolved", now))

    for inc in incidents:
        if str(inc.id) in dirty:
            store.save(inc)
    return report


def _place(
    f: Finding, incidents: list[Incident], now: datetime, known_for: KnownFor
) -> tuple[Incident, Event | None]:
    """The incident this finding belongs to, and the event if it's new."""
    open_ = [i for i in incidents if i.status != "resolved"]
    for inc in open_:
        if inc.has_signature(f.sig.hash):
            return inc, None

    for inc in open_:
        same_tenant = any(i.tenant_id == f.tenant_id for i in inc.impacts)
        if same_tenant and abs(f.first_seen - inc.first_seen) <= LINK_WINDOW:
            inc.signatures = sorted({*inc.signatures, f.sig.hash})
            return inc, None

    resolved = [
        i
        for i in incidents
        if i.status == "resolved" and i.has_signature(f.sig.hash) and i.resolved_at is not None
    ]
    if resolved:
        inc = max(resolved, key=lambda i: i.resolved_at or now)
        if inc.resolved_at is not None and f.last_seen > inc.resolved_at:
            # After a fix that didn't hold: critical. After it merely
            # stopped, no fix ever claimed it: high (review of #274).
            inc.severity = "critical" if inc.resolution == "fixed" else worse(inc.severity, "high")
            inc.previous_fix, inc.previous_lesson = inc.fix_pr, inc.lesson_id
            inc.previous_resolution = inc.resolution
            inc.fix_pr, inc.lesson_id, inc.resolution = None, None, None
            inc.regression = True
            inc.status = "open"
            inc.resolved_at = None
            inc.impacts = []
            inc.first_seen = f.first_seen
            return inc, "incident_regressed"
        if inc.resolved_at is not None:
            # Old failures from before it resolved: nothing new.
            return inc, None

    new_id = uuid4()
    summary = redact_or_none(f.sig.text, known_for(f.tenant_id))
    return (
        Incident(
            id=new_id,
            signature=f.sig.hash,
            signatures=[f.sig.hash],
            summary=summary or f"{POINTER}{new_id}",
            severity=f.severity,
            first_seen=f.first_seen,
            last_seen=f.last_seen,
        ),
        "incident_opened",
    )


def _merge(inc: Incident, f: Finding) -> None:
    if inc.status == "resolved":
        return
    inc.severity = worse(inc.severity, f.severity)
    inc.first_seen = min(inc.first_seen, f.first_seen)
    inc.last_seen = max(inc.last_seen, f.last_seen)
    for imp in inc.impacts:
        if (imp.tenant_id, imp.project, imp.kind) == (f.tenant_id, f.project, f.kind):
            imp.job_ids = sorted({*imp.job_ids, *f.job_ids})
            imp.first_seen = min(imp.first_seen, f.first_seen)
            if f.last_seen >= imp.last_seen:
                imp.last_seen = f.last_seen
                imp.sample_error = f.sample_error
            return
    inc.impacts.append(
        Impact(
            tenant_id=f.tenant_id,
            project=f.project,
            kind=f.kind,
            job_ids=sorted(f.job_ids),
            sample_error=f.sample_error,
            first_seen=f.first_seen,
            last_seen=f.last_seen,
        )
    )


def _fingerprint(inc: Incident) -> tuple[object, ...]:
    return (
        inc.severity,
        inc.first_seen,
        inc.last_seen,
        tuple(inc.signatures),
        tuple(
            sorted(
                (i.tenant_id, i.project, i.kind, tuple(i.job_ids), i.last_seen) for i in inc.impacts
            )
        ),
    )


# ---- telling the operator ------------------------------------------------------


def _announce(
    inc: Incident,
    event: str,
    now: datetime,
    notify: Notify,
    record: Record,
    lesson_for: LessonFor = lambda _id: None,
) -> None:
    if event != "incident_escalated":
        record(_entry(inc, event, now))  # type: ignore[arg-type]
    lesson = lesson_for(inc.previous_lesson) if inc.previous_lesson else None
    subject, body = compose_operator_email(inc, event, lesson=lesson)
    try:
        notify(subject, body)
    except Exception as e:  # noqa: BLE001 - the sweep never fails on email
        logger.warning("incident email for %s failed: %s", inc.id, e)


def compose_operator_email(
    inc: Incident, event: str, *, lesson: str | None = None
) -> tuple[str, str]:
    """Private: goes to the operator only, so it names the tenants."""
    kinds = sorted({i.kind for i in inc.impacts})
    what = ", ".join(kinds) or "jobs"
    if event == "incident_regressed":
        lead = (
            f"came back after its fix in {inc.previous_fix}"
            if inc.previous_fix
            else "came back; no fix was ever merged for it"
        )
        subject = f"Incident REGRESSED ({inc.severity}): {what} failing"
    elif event == "incident_escalated":
        lead = f"now affects {inc.tenant_count} tenants"
        subject = f"Incident now CRITICAL: {what} failing in {inc.tenant_count} tenants"
    else:
        lead = "opened"
        subject = f"Incident ({inc.severity}): {what} failing"
    history: list[str] = []
    if event == "incident_regressed" and inc.previous_fix and lesson:
        history = [f"The lesson recorded after that fix: {lesson}", ""]
    lines = [
        f"Incident {inc.id} {lead}.",
        "",
        *history,
        f"What: {inc.summary}",
        f"Severity: {inc.severity}",
        f"Since: {inc.first_seen:%Y-%m-%d %H:%M} UTC; last {inc.last_seen:%H:%M} UTC",
        f"Failing jobs: {inc.occurrences}",
        "",
        "Affected (private, never posted publicly):",
    ]
    for i in sorted(inc.impacts, key=lambda x: (x.tenant_id, x.project, x.kind)):
        lines.append(f"  - tenant {i.tenant_id} / {i.project or '-'} / {i.kind}")
        lines.append(f"    {i.sample_error[:300]}")
    return subject, "\n".join(lines) + "\n"


def _entry(inc: Incident, event: Event, now: datetime) -> ActivityEntry:
    # Operator feed only: no tenant_id, so the row is the founder's.
    return ActivityEntry(
        timestamp=now,
        event=event,
        run_id=f"incident-{inc.id}",
        crew="incidents",
        project="",
        decision_id="",
        agents=(),
        error=None,
        tenant_id=None,
        extra={
            "incident_id": str(inc.id),
            "summary": inc.summary,
            "detail": private_detail(inc),
            "severity": inc.severity,
            "tenants": inc.tenant_count,
            "occurrences": inc.occurrences,
            "resolution": inc.resolution,
        },
    )


POINTER = "details in incident "


def private_detail(inc: Incident) -> str | None:
    """Readable text for the operator's own feed when the public summary is
    only a pointer: the latest sample with identifier shapes replaced. The
    feed is the founder's (no tenant id), never public."""
    if not inc.summary.startswith(POINTER) or not inc.impacts:
        return None
    latest = max(inc.impacts, key=lambda i: i.last_seen)
    text = redact(latest.sample_error, [latest.tenant_id])
    return text[:240].rstrip() + ("…" if len(text) > 240 else "")


# ---- production wiring ---------------------------------------------------------

ROW_WINDOW = timedelta(days=15)  # covers twice a weekly cadence


def read_job_rows(now: datetime) -> list[JobRow]:
    """Recent job rows across every tenant (the sweep is unscoped)."""
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, tenant_id, project, kind, status, attempts, last_error,
                   COALESCE(finished_at, heartbeat_at, claimed_at, created_at)
            FROM jobs
            WHERE created_at >= %s
            """,
            (now - ROW_WINDOW,),
        )
        return [
            JobRow(
                id=str(r[0]),
                tenant_id=str(r[1]),
                project=r[2],
                kind=r[3],
                status=r[4],
                attempts=int(r[5] or 0),
                last_error=r[6],
                at=r[7],
            )
            for r in cur.fetchall()
        ]


def read_tenant_projects() -> tuple[Cadences, dict[str, list[str]]]:
    """Ritual cadences per project, and each tenant's identifiers that must
    never reach a public text (D2's known layer)."""
    from minions.db.connection import connect
    from minions.scheduled.scheduler import cadence_hours

    cadences: Cadences = {}
    known: dict[str, set[str]] = {}
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT tenant_id, project, manifest_json FROM tenant_projects")
        for tenant_id, project, raw in cur.fetchall():
            t = str(tenant_id)
            m = raw if isinstance(raw, dict) else {}
            cadences[(t, project)] = {
                "scrum": cadence_hours(m, "scrum_cadence_hours"),
                "weekly_planning": cadence_hours(m, "planning_cadence_hours"),
            }
            ids = known.setdefault(t, {t})
            ids.add(project)
            ids.update(_identifiers(m))
    return cadences, {t: sorted(v) for t, v in known.items()}


def _identifiers(m: dict[str, object]) -> set[str]:
    out: set[str] = set()
    for key in ("name", "owner"):
        v = m.get(key)
        if isinstance(v, str) and v.strip():
            out.add(v.strip())
    source = m.get("source")
    if isinstance(source, dict):
        repo = source.get("repo")
        if isinstance(repo, str) and "/" in repo:
            owner, name = repo.split("/", 1)
            out.update({repo, owner, name})
    deploy = m.get("deploy")
    if isinstance(deploy, dict):
        url = deploy.get("production_url")
        if isinstance(url, str) and url:
            out.add(url)
    return out


def sweep_incidents(
    now: datetime,
    *,
    notify: Notify,
    record: Record,
    tracker: IssueTracker | None = None,
) -> SweepReport | None:
    """One sweep under a Postgres advisory lock, so overlapping dispatcher
    runs never open the same incident twice. None when another run holds
    the lock. With a ``tracker``, then files and updates each incident's
    public issue (D4), under the same lock so two runs can't file twice, and
    writes the lesson of every incident that resolved as fixed (D7)."""
    from minions.db.connection import connect
    from minions.incidents.store_factory import make_incident_store

    with connect() as conn, conn.cursor() as lock:
        lock.execute("SELECT pg_try_advisory_lock(hashtext('minions_incident_sweep'))")
        row = lock.fetchone()
        if not row or not row[0]:
            return None
        try:
            from minions.incidents.lessons import lesson_text, record_lessons
            from minions.incidents.store_factory import (
                make_diagnosis_store,
                make_lesson_store,
            )

            cadences, known = read_tenant_projects()
            everyone = {k for ids in known.values() for k in ids}
            store = make_incident_store()
            diagnoses = make_diagnosis_store()
            lessons = make_lesson_store()
            report = run_incident_sweep(
                rows=read_job_rows(now),
                store=store,
                now=now,
                cadences=cadences,
                known_for=lambda t: known.get(t, []),
                notify=notify,
                record=record,
                lesson_for=lesson_text(lessons),
            )
            if tracker is not None:
                from minions.incidents.issue import publish

                report.issues = publish(
                    store.list_recent(now - REGRESSION_LOOKBACK),
                    tracker,
                    now,
                    everyone,
                    store.save,
                    diagnoses=diagnoses,
                )
            try:
                report.lessons = record_lessons(
                    store.list_recent(now - REGRESSION_LOOKBACK),
                    diagnoses=diagnoses,
                    lessons=lessons,
                    known=everyone,
                    now=now,
                    save=store.save,
                )
            except Exception as e:  # noqa: BLE001 - retried next sweep
                logger.warning("recording incident lessons failed: %s", e)
            return report
        finally:
            lock.execute("SELECT pg_advisory_unlock(hashtext('minions_incident_sweep'))")
