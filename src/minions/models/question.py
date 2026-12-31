"""QuestionRecord — the inter-agent escalation channel.

When an agent can't answer something on its own (engineer crew hits an
ambiguous requirement, manager can't reconcile two proposals, …) it writes
a QuestionRecord targeting a higher-level role. If the target can't answer
either, the question escalates to the operator via the standard notifier.

Mirrors DecisionRecord in spirit — pydantic model, JSON+Postgres dual backend
through a factory, lightweight service layer for submit/answer/escalate.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class QuestionStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    ESCALATED = "escalated"  # bumped up to the operator
    CANCELLED = "cancelled"
    # Closed without an answer because it became moot: its PR or Decision
    # settled, or an older question asks the same thing (question-deadlines D2).
    WITHDRAWN = "withdrawn"
    # question-deadlines D1: the owner was emailed and the clock is running.
    ASKED = "asked"
    # The crew decided after the owner stayed silent (D4).
    DECIDED = "decided"
    # High risk, owner silent past the deadline: closed, owner told (D5).
    DROPPED = "dropped"


# Statuses still waiting on someone. Scrum blockers, HQ and the question
# sweep read these; everything else is closed.
LIVE_STATUSES = frozenset({QuestionStatus.OPEN, QuestionStatus.ESCALATED, QuestionStatus.ASKED})

Risk = Literal["low", "medium", "high"]
Authority = Literal["po", "cto", "owner"]


class QuestionRecord(BaseModel):
    """A question raised by one agent for resolution by another role or the operator."""

    id: UUID = Field(default_factory=uuid4)
    project: str

    asker_role: str  # role that needs an answer (e.g., "engineer")
    asker_agent_id: str  # specific agent (e.g., "engineer@Demo")
    target_role: str  # role expected to answer (e.g., "manager", "operator")

    question: str  # the actual question, one sentence preferred
    context: str | None = None  # optional longer-form context (logs, links)
    # project-direction C3: why the asker needs it, and what the crew assumes
    # if the owner does not answer by ``decide_at``. Optional; old rows have neither.
    why: str | None = None
    default_answer: str | None = None
    # project-direction B3: the direction this question belongs to. Its deadline
    # is handled by the direction meeting (the default becomes an assumption),
    # never by the PO's judged meeting.
    direction_id: str | None = None

    # Optional link back to the work-unit that triggered the question.
    related_decision_id: UUID | None = None
    related_pr_url: str | None = None
    # One Source of Truth PR 5 task 4 (#550 revision model): the payload
    # stores REFERENCES, not copied facts. The PR reference is the pair
    # (repo, number) parsed from the URL at filing; displays resolve the
    # PR's current state/title from the engineer-run record at read
    # time, never from a copy frozen into this record.
    related_pr_repo: str | None = None
    related_pr_number: int | None = None
    # The three records of a question's facts (task 4):
    #   filed_snapshot — the facts as filed (risk, references, question
    #     text), frozen at submit; never rewritten.
    #   approval_revision — the facts as they stood when the question was
    #     settled (answered/decided), captured once at settle time and
    #     never mutated by later syncs or displays. Execution binds to
    #     this revision.
    #   (The current live view is NOT stored — it is resolved at read.)
    filed_snapshot: dict | None = None
    approval_revision: dict | None = None
    # Set by the execution guard when an approval-time fact has changed
    # since the approval revision was captured: execution is blocked
    # and the question is re-asked with this reason recorded.
    approval_stale_reason: str | None = None
    # #779: typed episode projection is not a legacy answer or effect.
    # Persist the marker across model round-trips; legacy readers must not
    # interpret a bound row as free-text authority. No live binding yet.
    owner_answer_episode: dict | None = None

    status: QuestionStatus = QuestionStatus.OPEN
    answer: str | None = None
    answered_by: str | None = None  # role or "operator"
    answered_at: datetime | None = None

    escalated_at: datetime | None = None
    escalation_reason: str | None = None

    # Question-loop fix: the owner put this question away from the HQ
    # overlay ("Not now"); the waiting snapshot leaves it out of the
    # overlay's pages until this passes. An OVERLAY snooze only — the
    # question still counts as waiting, stays in the Decisions inbox, and
    # the sweep's email nudges do not read this field (a separate, known
    # follow-up). Written by the web snooze route into the payload — both
    # stores persist the whole record as JSON, so the field needs no
    # migration.
    snoozed_until: datetime | None = None

    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))

    # --- question-deadlines D1. All optional so older rows still parse. ---
    asked_at: datetime | None = None  # when the owner was first emailed
    nudges_sent: int = 0  # reminders after the ask; each step is sent once
    last_nudged_at: datetime | None = None
    decide_at: datetime | None = None  # when the crew judges (or drops) it
    risk: Risk | None = None
    risk_reason: str | None = None
    authority: Authority | None = None  # who holds it now
    judgment_queued_at: datetime | None = None  # the meeting was requested
    meeting_run_id: str | None = None
    decision: str | None = None
    # beta R6: for a PR-blocking question, the action the crew's decision
    # carries ("another_round" | "close" | "leave"); the worker applies it.
    pr_action: str | None = None
    decision_rationale: str | None = None
    devils_advocate: str | None = None
    judge_verdict: str | None = None
    follow_ups: list[str] = Field(default_factory=list)
    meeting_at: datetime | None = None  # when the judged meeting ran
    meeting_cost_usd: float | None = None  # reserved worst case, for the daily cap
    meeting_failure: str | None = None  # machinery failure detail (#424); the crew never decided
    # --- D5, D5b ---
    decided_by: str | None = None  # "product_owner" or "cto"
    recommendation: str | None = None  # the CTO's note to the owner when it won't decide
    digested_at: datetime | None = None  # a low-risk decision went out in the daily digest
    overridden_decision: str | None = None  # the crew's decision the owner replaced
    overridden_at: datetime | None = None
    reopened_at: datetime | None = None  # answered after it was dropped
    learning_recorded_at: datetime | None = None  # its pattern/correction note was written
    withdrawn_reason: str | None = None
    dropped_reason: str | None = None
    # War Room mode (#178 chunk 3): stamped by the war room sweep for a
    # question on a war room's project. P1 when it blocks P0/P1 work (it is
    # escalated to the owner at once), P2 otherwise.
    war_room_priority: Literal["p0", "p1", "p2"] | None = None
    war_room_id: str | None = None
    # ten-sprint-plan D5: a question about one sprint's goal. Its default is
    # the PO's draft; past its deadline the CTO, PO and PE settle it when
    # planning needs it (never the PO judgment meeting).
    # merge_pr (beta design rule 4): a crew-approved, green PR left for the
    # owner to merge. Asked at once, reminded, never judged or dropped.
    # floor_waiver (delivery-floor D3): a sprint closed below its delivery
    # floor; only the owner's own answer can waive it. Same exclusions.
    # sprint_review (delivery-floor D5): the owner's thumbs on a closed
    # sprint's shipped orders. Same exclusions — never judged or defaulted.
    kind: (
        Literal["sprint_goal", "architecture", "merge_pr", "floor_waiver", "sprint_review"] | None
    ) = None
    goal_sprint: int | None = None
    war_room_escalated_at: datetime | None = None
    # question-overlays D2: the work this question holds up, and only that
    # ("pr:<url>", "decision:<id>", "sprint_goal:<n>", "direction:<id>",
    # "nothing"). Older records: see ``questions.ask.blocks_of``.
    blocks: str | None = None

    @property
    def live(self) -> bool:
        return self.status in LIVE_STATUSES

    @property
    def notified(self) -> bool:
        """Whether the owner has been told this question's text (#423).

        ``asked_at`` is stamped when the question sweep first emails the
        owner; ``escalated_at`` when it is escalated to the operator.
        Once either is set, the question's text is frozen (see
        :func:`freeze_question_text`).
        """
        return self.asked_at is not None or self.escalated_at is not None


def freeze_question_text(
    existing: QuestionRecord | None, incoming: QuestionRecord
) -> QuestionRecord:
    """Freeze a notified question's text (#423, the #328/#400 principle).

    If ``existing`` was already notified to the owner and ``incoming``
    tries to change its ``question`` text, the notified text wins: the
    new wording is appended to ``context`` as additional context instead
    of silently replacing what the owner was asked. Anything else is
    returned unchanged.
    """
    if existing is None or not existing.notified:
        return incoming
    if existing.question == incoming.question:
        return incoming
    note = (
        "Additional context added after notification (the question text "
        "is frozen as first notified, #423): " + incoming.question.strip()
    )
    context = f"{incoming.context}\n\n{note}" if incoming.context else note
    return incoming.model_copy(update={"question": existing.question, "context": context})
