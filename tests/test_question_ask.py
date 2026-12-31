"""question-overlays task 1: one way to ask, with a why, a default and a scope."""

from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

import pytest

from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.ask import (
    NOTHING,
    ask,
    blocks_decision,
    blocks_of,
    blocks_pr,
    blocks_sprint_goal,
    valid_blocks,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "minions"
ALLOWED = {SRC / "questions" / "ask.py", SRC / "models" / "question.py"}


def _ask(**over: object) -> QuestionRecord:
    kw: dict[str, object] = {
        "project": "demo", "asker_role": "engineer", "question": "Which DB?",
        "why": "It decides the schema.", "default": "Postgres.", "blocks": NOTHING,
    }  # fmt: skip
    kw.update(over)
    return ask(**kw)  # type: ignore[arg-type]


def test_a_question_carries_why_default_and_scope() -> None:
    q = _ask(blocks=blocks_pr("https://github.com/o/r/pull/1"))
    assert q.why == "It decides the schema."
    assert q.default_answer == "Postgres."
    assert q.blocks == "pr:https://github.com/o/r/pull/1"
    assert q.asker_agent_id == "engineer@demo"
    assert q.target_role == "operator"


@pytest.mark.parametrize("field", ["why", "default"])
def test_no_why_or_default_is_refused(field: str) -> None:
    with pytest.raises(ValueError, match="why and a default"):
        _ask(**{field: "  "})


def test_an_unknown_scope_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown blocks"):
        _ask(blocks="everything")
    assert not valid_blocks("pr:")
    assert valid_blocks(blocks_sprint_goal(3))


def test_escalate_files_it_to_the_owner_at_once() -> None:
    q = _ask(escalate="a guardrail stopped the run")
    assert q.status is QuestionStatus.ESCALATED
    assert q.escalated_at is not None
    assert q.escalation_reason == "a guardrail stopped the run"


def test_older_questions_get_a_scope_from_their_links() -> None:
    d = uuid4()
    base = {"project": "p", "asker_role": "a", "asker_agent_id": "a@p", "target_role": "operator",
            "question": "q"}  # fmt: skip
    assert blocks_of(QuestionRecord(**base, related_decision_id=d)) == blocks_decision(d)
    assert blocks_of(QuestionRecord(**base, related_pr_url="u", related_decision_id=d)) == "pr:u"
    assert blocks_of(QuestionRecord(**base, direction_id="x")) == "direction:x"
    assert blocks_of(QuestionRecord(**base, kind="sprint_goal", goal_sprint=4)) == "sprint_goal:4"
    assert blocks_of(QuestionRecord(**base)) == NOTHING
    assert blocks_of(QuestionRecord(**base, blocks="pr:v", related_pr_url="u")) == "pr:v"


def test_every_question_is_filed_through_ask() -> None:
    """No module builds a QuestionRecord by hand (D1)."""
    offenders = []
    for path in SRC.rglob("*.py"):
        if path in ALLOWED:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"\bQuestionRecord\(", line):
                offenders.append(f"{path.relative_to(SRC)}:{n}")
    assert offenders == []


def test_the_goal_question_blocks_its_sprint_goal_only() -> None:
    from datetime import UTC, datetime

    from minions.goals.settle import Draft, goal_question

    draft = Draft(goal="Ship it", why="Because.", cites=["milestone"])
    q = goal_question("demo", 6, draft, now=datetime.now(UTC), cadence=None)
    assert q.blocks == "sprint_goal:6"
    assert q.default_answer == "Ship it"
