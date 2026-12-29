"""Blocker aging escalation sweep (#519).

A Task that lands in ``status="blocked"`` is the canonical blocked-work
record. The moment of the block is covered elsewhere — a guardrail block
files one owner question at block time (#410), a machinery block alerts
the platform operator — but nothing watched a blocker *age*. A blocker
could sit open for 76 hours while the crew's only visible response was
an assignment note on a crew card, and the owner was never told.

This sweep is the aging watch. For every blocked Task it tracks, on the
task's own payload (the store pattern the machinery counters already
use):

* ``blocked_since`` — when the block began (stamped by the block sites
  in ``execute_approved``; on first observation the sweep falls back to
  the task's ``updated_at``, the last write before the block, and
  stamps that so the clock is stable from then on).
* ``blocker_escalation`` — ``{level, last_at, question_id}`` for the
  last escalation this sweep filed.

Escalation goes through the one owner channel, the questions machinery
(:func:`minions.questions.ask.ask`), filed straight to the owner with
``authority="owner"`` — the same shape as the guardrail escalation in
``execute_approved``. The question sweep then owns the reminders
(nudges at 24h/72h) and the deadline.

Levels, by blocker age: level 1 at 24h, level 2 at 96h (24+72), level
3 at 264h (+7d), then weekly. A level is only filed when no earlier
escalation for the task is still live, so the owner never gets copies;
re-escalation happens when the previous question has closed (answered,
decided, dropped) and the blocker is *still* there at the next level.
When the task leaves ``blocked``, the live escalation is withdrawn —
it became moot — and the payload clock is reset, so a later re-block
starts fresh.

Machinery-blocked tasks are skipped: the operator was already alerted
when the retries ran out, and a platform failure is not owner homework.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from minions.models.question import QuestionStatus
from minions.questions.ask import ask, blocks_decision

if TYPE_CHECKING:
    from minions.questions.store_factory import QuestionStoreLike
    from minions.tasks.store_factory import TaskStoreLike

# execute_approved.MACHINERY_BLOCKED, duplicated as a literal so this
# module stays import-light: a task carrying it as its blocked_reason
# already alerted the platform operator and must never become an
# owner question.
MACHINERY_BLOCKED_REASON = "Minions hit a problem on its side; the operator has been told"

BLOCKER_AGE = "blocker-age:"

ESCALATE_AFTER = timedelta(hours=24)
# Gap before each next level, after the first: 72h, then weekly.
LEVEL_GAPS = (timedelta(hours=72), timedelta(days=7))


def _threshold(level: int) -> timedelta:
    """Blocker age at which escalation ``level`` (1-based) comes due."""
    age = ESCALATE_AFTER
    for i in range(1, level):
        age += LEVEL_GAPS[min(i - 1, len(LEVEL_GAPS) - 1)]
    return age


def _due_level(age: timedelta) -> int:
    """The highest escalation level ``age`` has reached (0 = none due)."""
    level = 0
    while _threshold(level + 1) <= age:
        level += 1
    return level


def _age_text(age: timedelta) -> str:
    hours = int(age.total_seconds() // 3600)
    if hours < 48:
        return f"{hours} hours"
    days = hours // 24
    return f"{days} day" if days == 1 else f"{days} days"


def _blocked_since(task) -> datetime:
    """When the block began: the payload stamp, else the task's last
    write before the block (``updated_at`` is stamped on every save)."""
    raw = task.payload.get("blocked_since")
    if raw:
        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            pass
    return task.updated_at


def _detail(task, since: datetime, age: timedelta) -> str:
    """The escalation's context, from the task record only. A field the
    record does not carry is stated as not recorded — never invented."""
    reason = task.payload.get("blocked_reason")
    attempts = task.payload.get("machinery_attempts")
    lines = [
        f"task: {task.title} ({task.id})",
        f"project: {task.project}",
    ]
    if task.sprint_number is not None:
        lines.append(f"sprint: {task.sprint_number}")
    lines += [
        f"decision: {task.decision_id}",
        f"owner: {task.owner_agent_id or 'unassigned'}",
        f"blocked since: {since:%Y-%m-%d %H:%M} UTC ({_age_text(age)})",
        f"reason: {reason or 'no reason recorded on the task'}",
        "crew attempts: "
        + (f"retried {attempts} time(s) on our side" if attempts else "no attempts recorded"),
    ]
    return "\n".join(lines)


class BlockerEscalationOutcome(BaseModel):
    task_id: str
    project: str
    status: Literal["escalated", "already_escalated", "waiting", "machinery", "resolved"]
    level: int | None = None
    question_id: str | None = None


class BlockerEscalationReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[BlockerEscalationOutcome] = Field(default_factory=list)

    @property
    def escalated(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "escalated")

    @property
    def resolved(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "resolved")


def run_blocker_escalation(
    *,
    task_store: TaskStoreLike,
    questions_store: QuestionStoreLike,
    now: datetime | None = None,
    dry_run: bool = False,
) -> BlockerEscalationReport:
    """Escalate Tasks blocked past their level's age to the owner.

    Cheap when nothing is blocked: one list per store, no writes.
    Never raises per task — one bad record must not stop the sweep.
    """
    now = now or datetime.now(tz=UTC)
    started = now.isoformat()
    tasks = task_store.list_all()
    questions = questions_store.list_all()
    live_by_key = {
        q.context: q
        for q in questions
        if q.live and q.context and q.context.startswith(BLOCKER_AGE)
    }
    tasks_by_id = {str(t.id): t for t in tasks}
    outcomes: list[BlockerEscalationOutcome] = []

    # 1. Auto-resolve: a live escalation whose task is no longer blocked
    # became moot. Withdraw it and reset the task's clock, so a later
    # re-block ages from its own start.
    for key, q in sorted(live_by_key.items()):
        task = tasks_by_id.get(key[len(BLOCKER_AGE) :].split("\n", 1)[0].strip())
        if task is not None and task.status == "blocked":
            continue
        if not dry_run:
            q.status = QuestionStatus.WITHDRAWN
            q.withdrawn_reason = "the blocker cleared — the task is no longer blocked"
            questions_store.save(q)
            if task is not None and (
                "blocked_since" in task.payload or "blocker_escalation" in task.payload
            ):
                task.payload.pop("blocked_since", None)
                task.payload.pop("blocker_escalation", None)
                task_store.save(task)
        outcomes.append(
            BlockerEscalationOutcome(
                task_id=key[len(BLOCKER_AGE) :].split("\n", 1)[0].strip(),
                project=q.project,
                status="resolved",
                question_id=str(q.id),
            )
        )

    # 2. Escalate aged blocked tasks, one live question per task.
    for task in tasks:
        if task.status != "blocked":
            continue
        if task.payload.get("blocked_reason") == MACHINERY_BLOCKED_REASON:
            outcomes.append(
                BlockerEscalationOutcome(
                    task_id=str(task.id), project=task.project, status="machinery"
                )
            )
            continue
        since = _blocked_since(task)
        age = now - since
        key = f"{BLOCKER_AGE}{task.id}"
        if any(k == key or k.startswith(key + "\n") for k in live_by_key):
            outcomes.append(
                BlockerEscalationOutcome(
                    task_id=str(task.id), project=task.project, status="already_escalated"
                )
            )
            continue
        state = task.payload.get("blocker_escalation") or {}
        level_done = int(state.get("level", 0)) if isinstance(state, dict) else 0
        due = _due_level(age)
        if due <= level_done:
            outcomes.append(
                BlockerEscalationOutcome(
                    task_id=str(task.id), project=task.project, status="waiting"
                )
            )
            continue
        age_text = _age_text(age)
        still = f"is still blocked — {age_text} now, escalation {due}" if due > 1 else None
        q = ask(
            project=task.project,
            asker_role="blocker_escalation",
            asker_agent_id=f"blocker_escalation@{task.project}",
            question=(
                f'"{task.title}" ({task.project}) '
                + (still or f"has been blocked for {age_text}")
                + " — unblock it, re-plan it, or drop it?"
            ),
            context=f"{key}\n\n{_detail(task, since, age)}",
            why=(
                f"Sprint work in {task.project} is parked behind this task and the crew "
                f"has not cleared the blocker in {age_text}. It needs a person: lend "
                "capacity, change the plan, or drop the task."
            ),
            default=(
                "The task stays blocked and its sprint work stays parked. At the "
                "deadline the Product Owner decides how to go on, and you're told. "
                "Other work goes on."
            ),
            blocks=blocks_decision(task.decision_id),
            related_decision_id=task.decision_id,
            escalate=f"a blocker has been open for {age_text} with no crew resolution",
            authority="owner",
            created_at=now,
        )
        if not dry_run:
            questions_store.save(q)
            task.payload["blocked_since"] = since.isoformat()
            task.payload["blocker_escalation"] = {
                "level": due,
                "last_at": now.isoformat(),
                "question_id": str(q.id),
            }
            task_store.save(task)
        outcomes.append(
            BlockerEscalationOutcome(
                task_id=str(task.id),
                project=task.project,
                status="escalated",
                level=due,
                question_id=str(q.id),
            )
        )

    return BlockerEscalationReport(
        started_at=started,
        finished_at=datetime.now(tz=UTC).isoformat(),
        outcomes=outcomes,
    )
