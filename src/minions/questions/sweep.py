"""The question sweep: deadlines for questions (question-deadlines D1, D2).

Runs after every worker pass, outside any tenant scope, with no LLM. For
each live question it applies the first rule that fits:

1. **Moot** → ``withdrawn`` with a reason: its PR merged or closed, its
   Decision was rejected or timed out, or an older live question in the
   same project asks the same thing.
2. **The Principal Engineer's** (leadership-kpis D3) → never taken to the
   owner. Unanswered at the decide deadline, it is withdrawn and the asker's
   default stands. Owner-only topics and escalated questions are not held.
3. **Not yet asked** → the PO takes it and asks the owner. Escalated
   questions are taken at once; ``open`` questions aimed at a role after
   24 hours. Owner-only topics (money, credentials, legal, protected paths)
   are ``high`` risk here, before any model, and stay with the owner.
4. **Deadline passed** → a high-risk question the owner never answered is
   ``dropped`` and the owner told; any other is handed to the PO's judged
   meeting (``queue_judgment``, wired in chunk 2) once.
5. **A reminder is due** (24 h, 72 h after the ask) → one nudge per step.

Emails are batched: one per workspace per sweep, whatever the number of
questions in it, so a backlog of 40 starts as one email, not 40. A
workspace's changes are saved only after its email went out, so a failed
send is retried next sweep and a nudge is never sent twice.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from minions.activity import ActivityEntry, Event
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.attribution import asker_line

if TYPE_CHECKING:
    from psycopg import Connection

logger = logging.getLogger(__name__)

LOCK_KEY = "minions_question_sweep"
HEARTBEAT = "question_sweep"  # its ops_heartbeats row
MIN_INTERVAL = timedelta(minutes=15)  # the dispatcher runs every 5
# A meeting whose job died (provider outage past its retries) is queued
# again after a day. The job's dedupe key stops a second one while it runs.
REQUEUE_AFTER = timedelta(hours=24)

PrState = Callable[[str], str | None]  # url -> "open" | "merged" | "closed" | None (unknown)
DecisionState = Callable[[UUID], str | None]  # id -> status value | None (unknown)
Send = Callable[[str, str, str], None]  # tenant_id, subject, body
Save = Callable[[QuestionRecord], None]
Record = Callable[[ActivityEntry], None]
QueueJudgment = Callable[[str, QuestionRecord], None]  # tenant_id, question
# tenant_id, question, "correction" | "pattern": writes the PO's learning note
Learn = Callable[[str, QuestionRecord, str], None]

DIGEST_EVERY = timedelta(hours=24)  # low-risk decisions: at most one digest a day
PATTERN_AFTER = timedelta(days=7)  # a decision nobody overrode for a week stood

# Topics only the owner may settle (D3). Matched on the question itself, not
# its context: contexts quote PR threads where "token" means LLM tokens.
_OWNER_ONLY_WORDS = re.compile(
    r"\b(?:money|budget|spend(?:ing)?|price|pricing|payments?|billing|invoices?|"
    r"credentials?|secrets?|api[ -]?keys?|tokens?|passwords?|licen[cs](?:e|es|ing)|"
    r"legal|contracts?|terms of (?:service|use)|gdpr|privacy policy|"
    r"delete (?:all |the |user |customer )?data|data deletion)\b",
    re.IGNORECASE,
)
# Protected paths are matched anywhere: naming one is never incidental.
_PROTECTED_PATHS = re.compile(
    r"(?:agents/safety\.py|incidents/redaction\.py|(?<![\w.])\.env\b|\.github/workflows/)"
)


_ABANDONED = frozenset({"rejected", "timed_out"})


@dataclass(frozen=True)
class Clocks:
    """When to remind, decide, and take a role's question (D1 defaults)."""

    nudges: tuple[timedelta, ...] = (timedelta(hours=24), timedelta(hours=72))
    decide_after: timedelta = timedelta(hours=96)
    adopt_after: timedelta = timedelta(hours=24)

    @classmethod
    def from_env(cls) -> Clocks:
        base = cls()
        nudges, decide = base.nudges, base.decide_after
        raw = os.environ.get("MINIONS_QUESTION_NUDGE_HOURS", "").strip()
        if raw:
            try:
                parsed = tuple(sorted(timedelta(hours=float(h)) for h in raw.split(",") if h))
                if parsed:
                    nudges = parsed
            except ValueError:
                logger.warning("ignoring MINIONS_QUESTION_NUDGE_HOURS=%r", raw)
        raw = os.environ.get("MINIONS_QUESTION_DECIDE_AFTER_HOURS", "").strip()
        if raw:
            try:
                decide = timedelta(hours=float(raw))
            except ValueError:
                logger.warning("ignoring MINIONS_QUESTION_DECIDE_AFTER_HOURS=%r", raw)
        # A deadline before the last reminder would skip it; keep the order.
        decide = max(decide, nudges[-1] + timedelta(hours=1)) if nudges else decide
        return cls(nudges=nudges, decide_after=decide, adopt_after=base.adopt_after)


@dataclass(frozen=True)
class LiveQuestion:
    tenant_id: str
    record: QuestionRecord


@dataclass
class QuestionSweepReport:
    withdrawn: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    nudged: list[str] = field(default_factory=list)
    judgment_queued: list[str] = field(default_factory=list)
    judgment_due: list[str] = field(default_factory=list)  # due, nothing to queue it with yet
    dropped: list[str] = field(default_factory=list)
    digested: list[str] = field(default_factory=list)
    learned: list[str] = field(default_factory=list)
    emails: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(
            self.withdrawn
            or self.asked
            or self.nudged
            or self.judgment_queued
            or self.dropped
            or self.digested
            or self.learned
        )


def owner_only_reason(q: QuestionRecord) -> str | None:
    """Why only the owner may settle ``q``, or None. Deterministic (D3)."""
    m = _OWNER_ONLY_WORDS.search(q.question)
    if m:
        return f"owner-only topic: {m.group(0).lower()}"
    m = _PROTECTED_PATHS.search(f"{q.question}\n{q.context or ''}")
    if m:
        return f"touches a protected path: {m.group(0)}"
    return None


def pe_held(q: QuestionRecord) -> bool:
    """A design question that stays in the Principal Engineer's queue and off
    the owner's (leadership-kpis D3). web/lib/pe-queue.ts says the same."""
    return (
        q.target_role == "principal_engineer"
        and q.escalated_at is None
        and q.authority not in ("cto", "owner")
        and owner_only_reason(q) is None
    )


def _normalized(q: QuestionRecord) -> tuple[str, str, str, str]:
    text = re.sub(r"[^a-z0-9]+", " ", q.question.lower()).strip()
    return (q.project, text, q.related_pr_url or "", str(q.related_decision_id or ""))


def _moot_reason(
    q: QuestionRecord,
    seen: dict[tuple[str, str, str, str], list[QuestionRecord]],
    pr_state: PrState,
    decision_state: DecisionState,
) -> str | None:
    if q.related_pr_url:
        state = pr_state(q.related_pr_url)
        if state in ("merged", "closed"):
            return f"PR {state}"
    if q.related_decision_id is not None:
        # Only abandoned work makes a question moot. An executed Decision
        # shipped without the answer: a product question raised while
        # planning it ("who is the target user?") still stands.
        status = decision_state(q.related_decision_id)
        if status in _ABANDONED:
            return f"Decision {status}"
    # The identical-text check is a text normalization, but two questions
    # the guardrail filer stamped as DIFFERENT incidents (#833 r3 — e.g.
    # two tasks in one decision stopped on the same path, whose question
    # text is built from the same decision summary) are not duplicates of
    # each other, however alike their wording. Only a pair that is not
    # proven distinct — either side unstamped, or the same incident —
    # counts as the same question.
    own_incident = (q.filed_snapshot or {}).get("incident_key")
    for first in seen.get(_normalized(q), []):
        first_incident = (first.filed_snapshot or {}).get("incident_key")
        if own_incident and first_incident and own_incident != first_incident:
            continue
        return f"same question as {str(first.id)[:8]}"
    return None


# How long the owner has to answer a direction meeting's question before its
# default becomes an assumption (project-direction B3).
DIRECTION_ANSWER_WINDOW = timedelta(hours=72)


@dataclass
class _Mail:
    asked: list[QuestionRecord] = field(default_factory=list)
    nudged: list[QuestionRecord] = field(default_factory=list)
    dropped: list[QuestionRecord] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.asked or self.nudged or self.dropped)


def run_question_sweep(
    items: Iterable[LiveQuestion],
    *,
    now: datetime,
    save: Save,
    pr_state: PrState,
    decision_state: DecisionState,
    send: Send,
    record: Record = lambda _e: None,
    queue_judgment: QueueJudgment | None = None,
    clocks: Clocks | None = None,
    learn: Learn | None = None,
) -> QuestionSweepReport:
    clocks = clocks or Clocks()
    report = QuestionSweepReport()
    by_tenant: dict[str, list[QuestionRecord]] = {}
    settled: dict[str, list[QuestionRecord]] = {}  # decided or answered after a meeting
    for item in items:
        if item.record.live:
            by_tenant.setdefault(item.tenant_id, []).append(item.record)
        elif item.record.status in (QuestionStatus.DECIDED, QuestionStatus.ANSWERED):
            settled.setdefault(item.tenant_id, []).append(item.record)
    for tenant_id, done in sorted(settled.items()):
        _digest(tenant_id, done, now=now, save=save, send=send, report=report)
        if learn is not None:
            _learn(tenant_id, done, now=now, save=save, learn=learn, report=report)

    for tenant_id, questions in sorted(by_tenant.items()):
        questions.sort(key=lambda q: (q.created_at, str(q.id)))
        seen: dict[tuple[str, str, str, str], list[QuestionRecord]] = {}
        mail = _Mail()
        pending: list[tuple[QuestionRecord, Event]] = []  # saved after the email

        for q in questions:
            try:
                reason = _moot_reason(q, seen, pr_state, decision_state)
            except Exception as e:  # noqa: BLE001 - unknown is not moot
                logger.warning("moot check failed for %s: %s", q.id, e)
                reason = None
            if reason is not None:
                q.status = QuestionStatus.WITHDRAWN
                q.withdrawn_reason = reason
                _commit(q, "question_withdrawn", tenant_id, now, save, record, report)
                report.withdrawn.append(str(q.id))
                continue
            seen.setdefault(_normalized(q), []).append(q)

            if pe_held(q):
                if now >= q.created_at + clocks.decide_after:
                    q.status = QuestionStatus.WITHDRAWN
                    q.withdrawn_reason = "the Principal Engineer did not answer; the default stands"
                    _commit(q, "question_withdrawn", tenant_id, now, save, record, report)
                    report.withdrawn.append(str(q.id))
                continue

            if q.asked_at is None:
                waited = now - q.created_at
                # A direction meeting's questions are for the owner from the
                # start: asked on the next sweep, not after a role had its day.
                if (
                    q.status is QuestionStatus.OPEN
                    and q.direction_id is None
                    and q.kind
                    not in (
                        "sprint_goal",
                        "architecture",
                        "merge_pr",
                        "floor_waiver",
                        "sprint_review",
                    )
                    and waited < clocks.adopt_after
                ):
                    continue
                _adopt(q, now, clocks)
                mail.asked.append(q)
                pending.append((q, "question_asked"))
                continue

            if q.kind == "architecture":
                # A suggestion blocks nothing: no reminders, no PO judgment. Unanswered
                # by its deadline, the default ("not now") stands.
                if q.decide_at is not None and now >= q.decide_at:
                    q.status = QuestionStatus.WITHDRAWN
                    q.withdrawn_reason = "no answer: not now"
                    _commit(q, "question_withdrawn", tenant_id, now, save, record, report)
                    report.withdrawn.append(str(q.id))
                continue

            # The direction meeting takes its default as an assumption when it
            # revises; no PO judgment, no drop (project-direction B3). A sprint
            # goal is settled by the CTO, PO and PE when planning needs it
            # (ten-sprint-plan D5). Neither skips its reminders any more: the
            # hello-minions goal question went silent 30 minutes after it was
            # asked, while the planning it waited on was blocked (beta R4).
            no_deadline_action = q.direction_id is not None or q.kind in (
                "sprint_goal",
                "merge_pr",
                "floor_waiver",
                "sprint_review",
            )
            if q.decide_at is not None and now >= q.decide_at and not no_deadline_action:
                if q.authority == "owner":
                    q.status = QuestionStatus.DROPPED
                    q.dropped_reason = (
                        f"high risk ({q.risk_reason or 'owner-only'}); "
                        f"no answer by {_day(q.decide_at)}"
                    )
                    mail.dropped.append(q)
                    pending.append((q, "question_dropped"))
                elif q.judgment_queued_at is None or now - q.judgment_queued_at >= REQUEUE_AFTER:
                    if queue_judgment is None:
                        report.judgment_due.append(str(q.id))
                        continue
                    try:
                        queue_judgment(tenant_id, q)
                    except Exception as e:  # noqa: BLE001 - retried next sweep
                        report.errors.append(f"queue judgment {q.id}: {e}")
                        continue
                    q.judgment_queued_at = now
                    _commit(q, "question_judgment_queued", tenant_id, now, save, record, report)
                    report.judgment_queued.append(str(q.id))
                continue

            due = sum(1 for offset in clocks.nudges if now >= q.asked_at + offset)
            if due > q.nudges_sent:
                # A late sweep sends one reminder for every step it missed.
                q.nudges_sent = due
                q.last_nudged_at = now
                mail.nudged.append(q)
                pending.append((q, "question_nudged"))

        if not mail:
            continue
        try:
            subject, body = compose_email(mail, now)
            send(tenant_id, subject, body)
        except Exception as e:  # noqa: BLE001 - nothing saved; retried next sweep
            report.errors.append(f"email to {tenant_id}: {type(e).__name__}: {e}")
            continue
        report.emails += 1
        for q, event in pending:
            _commit(q, event, tenant_id, now, save, record, report)
            {
                "question_asked": report.asked,
                "question_nudged": report.nudged,
                "question_dropped": report.dropped,
            }[event].append(str(q.id))
    return report


def _digest(
    tenant_id: str,
    done: list[QuestionRecord],
    *,
    now: datetime,
    save: Save,
    send: Send,
    report: QuestionSweepReport,
) -> None:
    """Low-risk decisions reach the owner in one email a day (D5b)."""
    from minions.questions.judgment import compose_digest

    pending = [
        q for q in done
        if q.status is QuestionStatus.DECIDED and q.risk == "low" and q.digested_at is None
    ]  # fmt: skip
    if not pending:
        return
    last = max((q.digested_at for q in done if q.digested_at), default=None)
    if last is not None and now - last < DIGEST_EVERY:
        return
    pending.sort(key=lambda q: q.meeting_at or q.created_at)
    try:
        send(tenant_id, *compose_digest(pending))
    except Exception as e:  # noqa: BLE001 - nothing marked; retried next sweep
        report.errors.append(f"digest to {tenant_id}: {type(e).__name__}: {e}")
        return
    report.emails += 1
    for q in pending:
        q.digested_at = now
        try:
            save(q)
        except Exception as e:  # noqa: BLE001
            report.errors.append(f"save {q.id}: {type(e).__name__}: {e}")
            continue
        report.digested.append(str(q.id))


def _learn(
    tenant_id: str,
    done: list[QuestionRecord],
    *,
    now: datetime,
    save: Save,
    learn: Learn,
    report: QuestionSweepReport,
) -> None:
    """Each meeting's outcome teaches the PO (D5b): an override is a
    correction; a decision that stood for a week is a pattern."""
    for q in done:
        if q.learning_recorded_at is not None or q.meeting_at is None:
            continue
        if q.status is QuestionStatus.ANSWERED and q.overridden_decision:
            kind = "correction"
        elif q.status is QuestionStatus.DECIDED and now - q.meeting_at >= PATTERN_AFTER:
            kind = "pattern"
        else:
            continue
        try:
            learn(tenant_id, q, kind)
        except Exception as e:  # noqa: BLE001 - retried next sweep
            report.errors.append(f"learn {q.id}: {type(e).__name__}: {e}")
            continue
        q.learning_recorded_at = now
        try:
            save(q)
        except Exception as e:  # noqa: BLE001
            report.errors.append(f"save {q.id}: {type(e).__name__}: {e}")
            continue
        report.learned.append(str(q.id))


def _adopt(q: QuestionRecord, now: datetime, clocks: Clocks) -> None:
    """The PO takes the question and asks the owner (D1)."""
    if q.direction_id is not None:
        q.status = QuestionStatus.ASKED
        q.asked_at = now
        q.nudges_sent = 0
        q.decide_at = now + DIRECTION_ANSWER_WINDOW
        return
    if q.kind == "architecture":
        q.status = QuestionStatus.ASKED
        q.asked_at = now
        q.nudges_sent = 0
        q.authority = "po"
        q.decide_at = now + timedelta(days=7)
        return
    if q.kind == "merge_pr":
        # Beta design rule 4: merging is the owner's call. No deadline, so no
        # PO judgment and no drop: it is reminded, and withdrawn when the PR
        # merges or closes.
        q.status = QuestionStatus.ASKED
        q.asked_at = now
        q.nudges_sent = 0
        q.authority = "owner"
        q.decide_at = None
        return
    if q.kind in ("floor_waiver", "sprint_review"):
        # Delivery-floor D3/D5: waiving a sprint's floor and grading a
        # sprint's shipped orders are the owner's acts or they do not
        # exist. Like merge_pr: no deadline, no PO judgment, no drop —
        # asked at once and reminded until the owner answers.
        q.status = QuestionStatus.ASKED
        q.asked_at = now
        q.nudges_sent = 0
        q.authority = "owner"
        q.decide_at = None
        return
    if q.kind == "sprint_goal":
        # Asked at once; its deadline was set when it was filed (D5).
        q.status = QuestionStatus.ASKED
        q.asked_at = now
        q.nudges_sent = 0
        q.authority = "po"
        if q.decide_at is None:
            q.decide_at = now + DIRECTION_ANSWER_WINDOW
        return
    reason = owner_only_reason(q)
    if reason is not None:
        q.risk, q.risk_reason, q.authority = "high", reason, "owner"
    else:
        q.authority = "po"
    q.status = QuestionStatus.ASKED
    q.asked_at = now
    q.nudges_sent = 0
    q.decide_at = now + clocks.decide_after


def _commit(
    q: QuestionRecord,
    event: Event,
    tenant_id: str,
    now: datetime,
    save: Save,
    record: Record,
    report: QuestionSweepReport,
) -> None:
    try:
        save(q)
    except Exception as e:  # noqa: BLE001 - retried next sweep
        report.errors.append(f"save {q.id}: {type(e).__name__}: {e}")
        return
    try:
        record(_entry(q, event, tenant_id, now))
    except Exception as e:  # noqa: BLE001 - the feed is best-effort
        logger.debug("activity for %s failed: %s", q.id, e)


def _entry(q: QuestionRecord, event: Event, tenant_id: str, now: datetime) -> ActivityEntry:
    return ActivityEntry(
        timestamp=now,
        event=event,
        run_id=f"question-{q.id}",
        crew="questions",
        project=q.project,
        decision_id=str(q.related_decision_id or ""),
        agents=("po",),
        tenant_id=tenant_id,
        extra={
            "question_id": str(q.id),
            "question": q.question[:200],
            "risk": q.risk,
            "authority": q.authority,
            "decide_at": q.decide_at.isoformat() if q.decide_at else None,
            "nudges_sent": q.nudges_sent,
            "reason": q.withdrawn_reason or q.dropped_reason,
        },
    )


# ---- email ---------------------------------------------------------------------
#
# The owner's digest is a quick read, not an essay: short lines, one idea
# per line, in a fixed order. Prose is cleaned before it is capped — raw
# record ids are stripped (an id belongs only in the Answer command, where
# it can be pasted) and whitespace is collapsed — and each block carries
# exactly one "If you don't answer" line: the record's own default when it
# has one, else the composer's consequence for its case. Never both.

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_UUID_RE = re.compile(rf"\b{_UUID}\b")
# A "label: <id>;" pair loses the label too — the id was its whole value.
_LABELLED_ID_RE = re.compile(rf"\b[\w-]+:\s*{_UUID}\s*;\s*")

QUESTION_CAP = 200
SHORT_CAP = 160


def _day(when: datetime) -> str:
    return f"{when:%a %b} {when.day}"


def _clean(text: str, cap: int) -> str:
    """One short line from LLM prose: ids out, whitespace collapsed, and
    capped — at a sentence boundary when one falls inside the cap, else
    hard-cut with an ellipsis."""
    text = _LABELLED_ID_RE.sub("", text)
    text = _UUID_RE.sub("", text)
    text = " ".join(text.split())
    text = re.sub(r"\(\s*\)", " ", text)  # parens left empty by a stripped id
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)  # space before punctuation
    text = re.sub(r"([a-z]):;", r"\1:", text)  # "decision: ;" after an id strip
    text = " ".join(text.split()).strip(" ,;")
    if len(text) <= cap:
        return text
    cut = text[:cap]
    boundary = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if boundary >= cap * 3 // 5:
        return cut[: boundary + 1]
    space = cut.rfind(" ")
    if space >= cap - 20:  # don't saw a word in half when a gap is near
        cut = cut[:space]
    return cut.rstrip(" ,;:") + "…"


def _what_next(q: QuestionRecord) -> str:
    """The one-sentence consequence of silence, for the block's "If you
    don't answer" line. The deadline itself rides in the headline, so it
    is not repeated here."""
    if q.direction_id is not None:
        return (
            "the crew goes ahead on its default and lists it as an assumption "
            "in the direction you approve."
        )
    if q.kind == "sprint_goal":
        return (
            "if the sprint is planned first, the CTO, PO and PE choose the goal; "
            "that sprint then holds no high-risk work, and its plan says the goal "
            "was not confirmed."
        )
    if q.authority == "owner":
        return "it is dropped and you're told what that leaves undone."
    return (
        "the Product Owner decides after a devil's advocate challenges it. "
        "You'll be told, and you can override."
    )


def question_block(q: QuestionRecord) -> list[str]:
    """One question as compact email lines, in reading order. Shared by
    the sweep digest and the escalation email (service.escalate_question)."""
    headline = f"[{q.project}] {asker_line(q)}"
    if q.decide_at is not None:
        headline += f" — answer by {_day(q.decide_at)}"
    lines = [headline, f"  {_clean(q.question, QUESTION_CAP)}"]
    if q.why:
        lines.append(f"  Why: {_clean(q.why, SHORT_CAP)}")
    if q.default_answer:
        lines.append(f"  If you don't answer: {_clean(q.default_answer, QUESTION_CAP)}")
    else:
        lines.append(f"  If you don't answer: {_what_next(q)}")
    if q.authority == "owner":
        reason = re.sub(r"^owner-only topic:\s*", "", (q.risk_reason or "owner-only").strip())
        lines.append(f"  High risk (owner-only: {reason}): no one on the crew decides this.")
    if q.related_pr_url:
        lines.append(f"  PR: {q.related_pr_url}")
    if q.context:
        lines.append(f"  Context: {_clean(q.context, SHORT_CAP)}")
    lines.append(f'  Answer: HQ → Crew → Questions, or `minions questions answer {q.id} -a "..."`')
    return lines


def compose_email(mail: _Mail, now: datetime) -> tuple[str, str]:
    """One email for every question that changed in a workspace this sweep."""
    waiting = len(mail.asked) + len(mail.nudged)
    parts = []
    if waiting:
        parts.append(f"{waiting} question{'s' if waiting != 1 else ''} need your answer")
    if mail.dropped:
        parts.append(f"{len(mail.dropped)} dropped")
    subject = "[minions] " + ", ".join(parts)

    lines: list[str] = []
    sections = (
        ("New questions from the crew", mail.asked),
        ("Reminders", mail.nudged),
    )
    for title, qs in sections:
        if not qs:
            continue
        lines += [f"{title} ({len(qs)})", "=" * (len(title) + len(str(len(qs))) + 3), ""]
        for q in qs:
            lines += question_block(q)
            lines += [""]
    if mail.dropped:
        lines += [f"Dropped ({len(mail.dropped)})", "=" * 11, ""]
        for q in mail.dropped:
            lines += [
                f"[{q.project}] {_clean(q.question, QUESTION_CAP)}",
                f"  Why: {q.dropped_reason}",
                "  The work waiting on this answer won't go ahead. To reopen: answer in "
                f'HQ → Crew → Questions or run `minions questions answer {q.id} -a "..."`.',
                "",
            ]
    return subject, "\n".join(lines).rstrip() + "\n"


# ---- production wiring ---------------------------------------------------------

_LIVE_SQL = """
    SELECT tenant_id::text, payload FROM questions
    WHERE status IN ('open', 'escalated', 'asked')
       -- settled by a meeting: still owed a digest or a learning note
       OR (status IN ('decided', 'answered')
           AND payload->>'meeting_at' IS NOT NULL
           AND (payload->>'meeting_at')::timestamptz > now() - interval '30 days')
    ORDER BY created_at
"""


def read_live_questions(conn: Connection) -> list[LiveQuestion]:
    """Every tenant's live questions. Must run outside any tenant scope."""
    import json

    out: list[LiveQuestion] = []
    with conn.cursor() as cur:
        cur.execute(_LIVE_SQL)
        for tenant_id, payload in cur.fetchall():
            raw = payload if isinstance(payload, dict) else json.loads(payload)
            try:
                out.append(LiveQuestion(str(tenant_id), QuestionRecord.model_validate(raw)))
            except Exception as e:  # noqa: BLE001 - one bad row must not stop the sweep
                logger.warning("skipping unreadable question row: %s", e)
    return out


def sweep_questions(
    now: datetime,
    *,
    pr_state: PrState,
    decision_state: DecisionState,
    send: Send,
    record: Record,
    queue_judgment: QueueJudgment | None = None,
    learn: Learn | None = None,
) -> QuestionSweepReport | None:
    """One sweep under a Postgres advisory lock, so two overlapping worker
    passes can't send the same reminder. None when another run holds the
    lock, or one ran in the last 15 minutes."""
    from minions.db.connection import connect
    from minions.incidents.watchdog import record_heartbeat
    from minions.questions.store_postgres import PostgresQuestionStore

    with connect() as conn, conn.cursor() as lock:
        lock.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (LOCK_KEY,))
        row = lock.fetchone()
        if not row or not row[0]:
            return None
        try:
            lock.execute(
                "SELECT last_run_at FROM ops_heartbeats WHERE component = %s", (HEARTBEAT,)
            )
            last = lock.fetchone()
            if last and last[0] is not None and now - last[0] < MIN_INTERVAL:
                return None
            try:
                items = read_live_questions(conn)
            except Exception as e:
                record_heartbeat(HEARTBEAT, now, f"{type(e).__name__}: {e}")
                raise
            store = PostgresQuestionStore()
            report = run_question_sweep(
                items,
                now=now,
                save=store.save,
                pr_state=pr_state,
                decision_state=decision_state,
                send=send,
                record=record,
                queue_judgment=queue_judgment,
                clocks=Clocks.from_env(),
                learn=learn,
            )
            record_heartbeat(HEARTBEAT, now, "; ".join(report.errors)[:500] or None)
            return report
        finally:
            lock.execute("SELECT pg_advisory_unlock(hashtext(%s))", (LOCK_KEY,))


_PR_URL = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)")


def github_pr_state(token: str | None) -> PrState:
    """``pr_state`` backed by the GitHub API, cached for one sweep. Anything
    it can't read is unknown (None), never moot."""
    cache: dict[str, str | None] = {}

    def lookup(url: str) -> str | None:
        if url in cache:
            return cache[url]
        state: str | None = None
        m = _PR_URL.match(url.strip())
        if m and token:
            from minions.github.client import GitHubClient

            try:
                with GitHubClient(token=token, repo=m.group(1), timeout=10.0) as gh:
                    pr = gh.get_pull_request(int(m.group(2)))
                state = "merged" if pr.merged else ("closed" if pr.state == "closed" else "open")
            except Exception as e:  # noqa: BLE001 - unknown, not moot
                logger.debug("PR lookup %s failed: %s", url, e)
        cache[url] = state
        return state

    return lookup
