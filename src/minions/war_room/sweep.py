"""The war room sweep: cadence and escalation (openspec war-room-mode D4, #178).

Runs after each worker pass, next to the question sweep. For every war room
still marked active it:

1. **Ends an expired one** ("time box ran out") and tells the owner. The
   weekly schedule was never changed, so nothing else needs unwinding and
   P2 work simply carries on.
2. **Labels new questions** on the project. A question tied to a P0/P1
   task's PR or a P0/P1 sprint is a P1 blocker: it is escalated to the owner
   at once, with the action they need to take.
3. **Queues a re-plan** (``war_room_replan`` job) after a P0/P1 merge or a
   new blocker, at most once an hour.
4. **Sends the digest** at 08:00 and 16:00 in the project's timezone:
   shipped, blocked, needs you.

The core (``run_war_room_sweep``) is pure over its inputs and callbacks;
``sweep_war_rooms`` wires it to Postgres under an advisory lock.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from minions.models.question import QuestionRecord, QuestionStatus
from minions.war_room.models import WarRoom

if TYPE_CHECKING:
    from psycopg import Connection

    from minions.war_room.store import WarRoomStoreLike

logger = logging.getLogger(__name__)

DIGEST_TIMES = (time(8, 0), time(16, 0))
REPLAN_EVERY = timedelta(hours=1)
LOCK_KEY = "minions:war_room_sweep"
URGENT = ("p0", "p1")
LIVE_QUESTION_STATUSES = (QuestionStatus.OPEN, QuestionStatus.ESCALATED, QuestionStatus.ASKED)


@dataclass(frozen=True)
class TaskView:
    """A task planned under the war room (tasks.payload->>'war_room_id')."""

    title: str
    priority: str | None
    status: str
    pr_url: str | None = None
    completed_at: datetime | None = None


@dataclass
class RoomInput:
    room: WarRoom
    tasks: list[TaskView] = field(default_factory=list)
    questions: list[QuestionRecord] = field(default_factory=list)
    # Decisions on the project planned under this room with a P0/P1 label.
    urgent_decision_ids: set[str] = field(default_factory=set)
    pending_proposals: list[str] = field(default_factory=list)
    timezone: str = "UTC"
    # The tenant_projects slug the job queue keys this project by; None for
    # the founder's projects, which plan from the org repo's crons.
    job_project: str | None = None


Send = Callable[[str, str, str], None]  # (tenant_id, subject, body)
EnqueueReplan = Callable[[WarRoom, str, str], None]  # (room, job_project, reason)


@dataclass
class WarRoomSweepReport:
    ended: list[str] = field(default_factory=list)
    escalated: list[str] = field(default_factory=list)
    labelled: int = 0
    replans: list[str] = field(default_factory=list)
    digests: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.ended or self.escalated or self.labelled or self.replans or self.digests)


# ---- pure helpers ----------------------------------------------------------


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def latest_digest_slot(now: datetime, tz: str | None) -> datetime:
    """The most recent 08:00 or 16:00 (in ``tz``) at or before ``now``, in UTC."""
    z = zone(tz)
    local = now.astimezone(z)
    for day in (local.date(), local.date() - timedelta(days=1)):
        for t in sorted(DIGEST_TIMES, reverse=True):
            slot = datetime.combine(day, t, tzinfo=z)
            if slot <= local:
                return slot.astimezone(UTC)
    raise AssertionError("unreachable: yesterday 16:00 is always in the past")


def time_left(room: WarRoom, now: datetime) -> str:
    mins = int((room.ends_at - now).total_seconds() // 60)
    if mins <= 0:
        return "time box ran out"
    h, m = divmod(mins, 60)
    return f"{h}h {m}m left" if h else f"{m}m left"


def classify_question(q: QuestionRecord, inp: RoomInput) -> Literal["p1", "p2"]:
    """P1 if the question blocks P0/P1 work, else P2 (D2: P1 = blocker)."""
    urgent_prs = {t.pr_url for t in inp.tasks if t.priority in URGENT and t.pr_url}
    if q.related_pr_url and q.related_pr_url in urgent_prs:
        return "p1"
    if q.related_decision_id and str(q.related_decision_id) in inp.urgent_decision_ids:
        return "p1"
    return "p2"


def _subject(room: WarRoom, what: str) -> str:
    return f"[minions/{room.project}] War room {what}"


def blocker_email(room: WarRoom, q: QuestionRecord, now: datetime) -> tuple[str, str]:
    lines = [
        f"War room: {room.outcome}",
        f"{room.project} · {time_left(room, now)}",
        "",
        "This question blocks P0/P1 work, so it skipped the usual queue:",
        "",
        f"  {q.question}",
    ]
    if q.related_pr_url:
        lines += ["", f"Blocked PR: {q.related_pr_url}"]
    if q.context:
        lines += ["", "Context:", q.context[:1500]]
    lines += [
        "",
        "What you need to do: answer it in HQ → Decisions → Questions. The crew "
        "re-plans as soon as it's unblocked.",
    ]
    return _subject(room, f"blocker: {q.question[:60]}"), "\n".join(lines) + "\n"


def digest_email(inp: RoomInput, now: datetime) -> tuple[str, str]:
    room = inp.room
    since = room.last_digest_at or room.created_at
    shipped = [
        t
        for t in inp.tasks
        if t.priority in URGENT and t.status == "done" and t.completed_at and t.completed_at > since
    ]
    blocked = [t for t in inp.tasks if t.priority in URGENT and t.status == "blocked"]
    blockers = [
        q
        for q in inp.questions
        if q.war_room_priority == "p1" and q.status in LIVE_QUESTION_STATUSES
    ]
    open_urgent = [
        t for t in inp.tasks if t.priority in URGENT and t.status not in ("done", "cancelled")
    ]

    def bullet(t: TaskView) -> str:
        return f"- {t.priority.upper() if t.priority else ''} {t.title}" + (
            f" ({t.pr_url})" if t.pr_url else ""
        )

    lines = [f"War room: {room.outcome}", f"{room.project} · {time_left(room, now)}", ""]
    lines.append(f"Shipped since the last digest ({len(shipped)}):")
    lines += [bullet(t) for t in shipped] or ["- nothing merged yet"]
    lines += ["", f"Blocked ({len(blocked) + len(blockers)}):"]
    lines += [bullet(t) for t in blocked]
    lines += [f"- question: {q.question}" for q in blockers]
    if not blocked and not blockers:
        lines.append("- nothing")
    lines += ["", "Needs you:"]
    needs = [f"- approve: {s}" for s in inp.pending_proposals]
    needs += [f"- answer: {q.question}" for q in blockers]
    lines += needs or ["- nothing right now"]
    lines += ["", f"Still open: {len(open_urgent)} P0/P1 item(s). HQ → Decisions has the queue."]
    return _subject(room, f"digest: {room.outcome[:60]}"), "\n".join(lines) + "\n"


def ended_email(room: WarRoom, inp: RoomInput) -> tuple[str, str]:
    shipped = sum(1 for t in inp.tasks if t.priority == "p0" and t.status == "done")
    total = sum(1 for t in inp.tasks if t.priority == "p0")
    lines = [
        f"War room ended (time box ran out): {room.outcome}",
        f"{room.project} · P0 shipped: {shipped} of {total}",
        "",
        "The crew is back on its normal weekly cadence; P2 work carries on.",
        "Declare a new war room from HQ → Crew if the outcome still needs it.",
    ]
    return _subject(room, f"ended: {room.outcome[:60]}"), "\n".join(lines) + "\n"


# ---- the sweep ---------------------------------------------------------------


def run_war_room_sweep(
    inputs: list[RoomInput],
    *,
    now: datetime,
    store: WarRoomStoreLike,
    save_question: Callable[[QuestionRecord], None],
    send: Send,
    enqueue_replan: EnqueueReplan,
) -> WarRoomSweepReport:
    report = WarRoomSweepReport()
    for inp in inputs:
        try:
            _sweep_one(inp, now, store, save_question, send, enqueue_replan, report)
        except Exception as e:  # noqa: BLE001 - one room must not stop the others
            report.errors.append(f"{inp.room.project}: {type(e).__name__}: {e}")
    return report


def _sweep_one(
    inp: RoomInput,
    now: datetime,
    store: WarRoomStoreLike,
    save_question: Callable[[QuestionRecord], None],
    send: Send,
    enqueue_replan: EnqueueReplan,
    report: WarRoomSweepReport,
) -> None:
    room = inp.room
    tenant = room.tenant_id

    # 1. Expiry: record the end at the time box, tell the owner.
    if not room.is_live(now):
        if store.end_room(room.id, "time box ran out", room.ends_at) is not None:
            report.ended.append(room.project)
            subject, body = ended_email(room, inp)
            _send(send, tenant, subject, body, report)
        return

    # 2. Label new questions; escalate blockers at once.
    new_blocker = False
    for q in inp.questions:
        if q.created_at < room.created_at or q.status not in LIVE_QUESTION_STATUSES:
            continue
        if q.war_room_id == str(room.id) and q.war_room_priority is not None:
            continue
        q.war_room_priority = classify_question(q, inp)
        q.war_room_id = str(room.id)
        if q.war_room_priority == "p1" and q.war_room_escalated_at is None:
            if q.status is QuestionStatus.OPEN:
                q.status = QuestionStatus.ESCALATED
                q.escalated_at = now
                q.escalation_reason = "war room blocker (P1)"
            q.war_room_escalated_at = now
            subject, body = blocker_email(room, q, now)
            _send(send, tenant, subject, body, report)
            report.escalated.append(q.question[:80])
            new_blocker = True
        save_question(q)
        report.labelled += 1

    # 3. Re-plan after a P0/P1 merge or a new blocker, at most hourly.
    since = room.last_replan_at or room.created_at
    merged = [
        t
        for t in inp.tasks
        if t.priority in URGENT and t.status == "done" and t.completed_at and t.completed_at > since
    ]
    hour_ok = room.last_replan_at is None or now - room.last_replan_at >= REPLAN_EVERY
    if (merged or new_blocker) and hour_ok and inp.job_project is not None:
        reason = (
            f"{len(merged)} P0/P1 item(s) merged" if merged else "a blocker question was raised"
        )
        enqueue_replan(room, inp.job_project, reason)
        store.mark(room.id, last_replan_at=now)
        room.last_replan_at = now
        report.replans.append(f"{room.project}: {reason}")

    # 4. The twice-daily digest.
    slot = latest_digest_slot(now, inp.timezone)
    if slot > max(room.last_digest_at or room.created_at, room.created_at):
        subject, body = digest_email(inp, now)
        if _send(send, tenant, subject, body, report):
            store.mark(room.id, last_digest_at=now)
            room.last_digest_at = now
            report.digests.append(room.project)


def _send(send: Send, tenant: str, subject: str, body: str, report: WarRoomSweepReport) -> bool:
    try:
        send(tenant, subject, body)
    except Exception as e:  # noqa: BLE001 - recorded; retried on the next trigger
        report.errors.append(f"email {subject!r}: {type(e).__name__}: {e}")
        return False
    return True


# ---- production wiring ---------------------------------------------------------


def read_room_inputs(conn: Connection, rooms: list[WarRoom]) -> list[RoomInput]:
    """Everything the sweep needs about each room. Unscoped; every query
    filters by the room's tenant explicitly."""
    import json

    out: list[RoomInput] = []
    with conn.cursor() as cur:
        for room in rooms:
            inp = RoomInput(room=room)
            cur.execute(
                """
                SELECT title, payload->>'war_room_priority', status, pr_url, completed_at
                FROM tasks
                WHERE tenant_id = %s AND payload->>'war_room_id' = %s
                """,
                (room.tenant_id, str(room.id)),
            )
            inp.tasks = [TaskView(*r) for r in cur.fetchall()]
            cur.execute(
                """
                SELECT payload FROM questions
                WHERE tenant_id = %s AND project = %s
                  AND status IN ('open', 'escalated', 'asked') AND created_at >= %s
                """,
                (room.tenant_id, room.project, room.created_at),
            )
            for (payload,) in cur.fetchall():
                raw = payload if isinstance(payload, dict) else json.loads(payload)
                try:
                    inp.questions.append(QuestionRecord.model_validate(raw))
                except Exception as e:  # noqa: BLE001 - one bad row must not stop the sweep
                    logger.warning("war room: skipping unreadable question: %s", e)
            cur.execute(
                """
                SELECT id::text, status, payload->>'summary', payload->>'war_room_priority'
                FROM decisions
                WHERE tenant_id = %s AND project = %s
                  AND (payload->>'war_room_id' = %s OR status = 'pending')
                  AND COALESCE(payload->>'summary', '') NOT LIKE '%%[DRY RUN]%%'
                """,
                (room.tenant_id, room.project, str(room.id)),
            )
            for did, status, summary, prio in cur.fetchall():
                if prio in URGENT:
                    inp.urgent_decision_ids.add(did)
                if status == "pending":
                    inp.pending_proposals.append(summary or did)
            cur.execute(
                """
                SELECT project, manifest_json->>'timezone' FROM tenant_projects
                WHERE tenant_id = %s AND COALESCE(manifest_json->>'name', project) = %s
                LIMIT 1
                """,
                (room.tenant_id, room.project),
            )
            row = cur.fetchone()
            if row is not None:
                inp.timezone = row[1] or "UTC"
                inp.job_project = row[0]
            out.append(inp)
    return out


def sweep_war_rooms(
    now: datetime,
    *,
    send: Send,
    enqueue_replan: EnqueueReplan,
    founder_tenant_id: str | None = None,
) -> WarRoomSweepReport | None:
    """One sweep under a Postgres advisory lock, so two overlapping worker
    passes can't send the same digest. None when another run holds it."""
    from minions.db.connection import connect
    from minions.questions.store_postgres import PostgresQuestionStore
    from minions.war_room.store_postgres import PostgresWarRoomStore

    store = PostgresWarRoomStore()
    with connect() as conn, conn.cursor() as lock:
        lock.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (LOCK_KEY,))
        row = lock.fetchone()
        if not row or not row[0]:
            return None
        try:
            rooms = store.active_all()
            if not rooms:
                return WarRoomSweepReport()
            inputs = read_room_inputs(conn, rooms)
            for inp in inputs:
                # The founder plans from the org repo's crons, not the queue.
                if founder_tenant_id and inp.room.tenant_id == founder_tenant_id:
                    inp.job_project = None
            return run_war_room_sweep(
                inputs,
                now=now,
                store=store,
                save_question=PostgresQuestionStore().save,
                send=send,
                enqueue_replan=enqueue_replan,
            )
        finally:
            lock.execute("SELECT pg_advisory_unlock(hashtext(%s))", (LOCK_KEY,))
