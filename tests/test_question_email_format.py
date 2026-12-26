"""The owner question emails are a quick read (Sidd, Dec 24): short lines,
one "If you don't answer" per question, ids only in the Answer command."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.service import escalate_question
from minions.questions.sweep import _Mail, compose_email, question_block

NOW = datetime(2026, 12, 24, 20, 29, tzinfo=UTC)
DECIDE = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)  # a Tuesday
DECISION_ID = "55e4897e-97e5-407b-8b2d-e20a5f762e96"
TASK_ID = "4004a2af-8a27-4e54-8ce7-fe238e3692d5"
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def _q(**kw: object) -> QuestionRecord:
    fields: dict[str, object] = {
        "project": "ts-tally",
        "asker_role": "engineer_guardrail",
        "asker_agent_id": "engineer_guardrail@ts-tally",
        "target_role": "operator",
        "question": "Should the formatMoney contract change?",
        "status": QuestionStatus.ESCALATED,
        "created_at": NOW,
    }
    fields.update(kw)
    return QuestionRecord.model_validate(fields)


def _body(q: QuestionRecord) -> str:
    return compose_email(_Mail(asked=[q]), NOW)[1]


def test_no_uuid_outside_the_answer_command() -> None:
    q = _q(
        question=f"Stopped on decision {DECISION_ID} — edit the plan or drop it?",
        why=f"The guardrail halted task {TASK_ID} before any code changed.",
        context=f"decision: {DECISION_ID}; task: {TASK_ID}; reason: claim check failed.",
        default_answer="The work stays parked.",
    )
    for line in _body(q).splitlines():
        if line.strip().startswith("Answer:"):
            assert str(q.id) in line  # the one place an id belongs
        else:
            assert not _UUID_RE.search(line), line
    assert DECISION_ID not in _body(q) and TASK_ID not in _body(q)


def test_default_answer_and_what_next_never_both_render() -> None:
    # direction_id selects a _what_next case; the record also has a default.
    q = _q(direction_id="dir-1", default_answer="Solo developers.")
    body = _body(q)
    assert body.count("If you don't answer") == 1
    assert "If you don't answer: Solo developers." in body
    assert "goes ahead on its default" not in body


def test_the_composers_consequence_renders_without_a_default() -> None:
    q = _q(direction_id="dir-1")
    body = _body(q)
    assert body.count("If you don't answer") == 1
    assert "the crew goes ahead on its default" in body


def test_deadline_rides_in_the_headline() -> None:
    q = _q(decide_at=DECIDE)
    assert question_block(q)[0].endswith("— answer by Tue Dec 29")
    no_deadline = _q()
    assert "answer by" not in question_block(no_deadline)[0]


def test_a_long_question_is_truncated_with_an_ellipsis() -> None:
    long_q = "word " * 60 + "end."
    line = question_block(_q(question=long_q))[1].strip()
    assert line.endswith("…")
    assert len(line) <= 201


def test_a_long_question_prefers_a_sentence_boundary() -> None:
    first = (
        "First sentence settles the shape of the whole proposal and names the "
        "trade-off the crew has to make before any code changes land in the repo."
    )
    line = question_block(_q(question=first + " " + "filler " * 60))[1].strip()
    assert line == first
    assert "…" not in line


def test_the_screenshot_question_renders_compact() -> None:
    """The ts-tally guardrail email Sidd screenshotted on Dec 24, rebuilt."""
    q = _q(
        id=UUID("86b20b9f-4f33-45cd-9b6b-6c5111ec5b6b"),
        question=(
            "The engineer was stopped on Sprint 0 proposal for ts-tally (Decide and record "
            "formatMoney output format contract (Decision Record before implementation)) "
            "and opened no PR. Edit the plan so the claim holds, or tell the crew to drop it."
        ),
        why=(
            "A guardrail stopped the engineer before any code changed; the sprint's work "
            "stays parked until the plan is fixed or dropped."
        ),
        default_answer=(
            "Nothing in the repository changes and this sprint's blocked work stays parked. "
            "At the deadline the Product Owner decides how to go on, and you're told. "
            "Other work goes on."
        ),
        context=(
            f"Why it stopped: project: ts-tally; decision: {DECISION_ID}; task: Decide and "
            f"record formatMoney output format contract (Decision Record before "
            f"implementation) ({TASK_ID}); reason: claim check failed twice; no PR opened: "
            "[claim-1] `DECISION_RECORD.md`..."
        ),
        authority="owner",
        risk_reason="owner-only topic: contract",
        decide_at=DECIDE,
    )
    lines = question_block(q)
    assert lines[0] == (
        "[ts-tally] Raised by the system · Engineer guardrail — answer by Tue Dec 29"
    )
    assert lines[1].strip().endswith("and opened no PR.")
    assert "  High risk (owner-only: contract): no one on the crew decides this." in lines
    assert sum("If you don't answer" in line for line in lines) == 1
    context = next(line for line in lines if "Context:" in line)
    assert DECISION_ID not in context and TASK_ID not in context
    assert lines[-1].startswith("  Answer:")


class _Store:
    def __init__(self, q: QuestionRecord) -> None:
        self.q = q

    def get(self, _id: object) -> QuestionRecord:
        return self.q

    def save(self, q: QuestionRecord) -> None:
        self.q = q


class _Notifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def notify_text(self, *, subject: str, body: str) -> None:
        self.sent.append((subject, body))


def test_the_escalation_email_uses_the_same_compact_block() -> None:
    q = _q(
        question=f"Blocked on decision {DECISION_ID}: ship the workaround or wait?",
        context=f"decision: {DECISION_ID}; the deploy is parked behind this.",
        default_answer="Wait.",
    )
    n = _Notifier()
    escalate_question(uuid4(), store=_Store(q), notifier=n)  # type: ignore[arg-type]
    _, body = n.sent[0]
    lines = body.splitlines()
    assert lines[0] == "Project: ts-tally"
    assert lines[1].startswith("Target:")
    assert DECISION_ID not in body
    assert body.count("If you don't answer") == 1
    assert "If you don't answer: Wait." in body
    assert lines[-1].strip().startswith("Answer:")
