"""leadership-kpis task 1: design questions stay with the Principal Engineer."""

from __future__ import annotations

import pytest

from minions.models.question import QuestionStatus
from tests.test_question_sweep import T0, H, _q, _World


def _design(text: str = "Should retries live in the client?", **kw: object):
    fields: dict[str, object] = {
        "status": QuestionStatus.OPEN,
        "target_role": "principal_engineer",
        "created_at": T0,
    }
    return _q(text, **{**fields, **kw})


def test_it_never_reaches_the_owner_and_the_default_stands_at_the_deadline() -> None:
    q = _design()
    w = _World(q)
    assert not w.sweep(T0 + 95 * H).changed
    w.sweep(T0 + 96 * H)
    assert w.get(q).status is QuestionStatus.WITHDRAWN
    assert not w.emails and not w.queued


@pytest.mark.parametrize(
    "kw",
    [
        {"status": QuestionStatus.ESCALATED, "escalated_at": T0},
        {"text": "Can we raise the monthly budget for this?"},
    ],
)
def test_escalated_and_owner_only_questions_still_reach_the_owner(kw: dict[str, object]) -> None:
    q = _design(**kw)  # type: ignore[arg-type]
    w = _World(q)
    w.sweep(T0 + 24 * H)
    assert w.get(q).status is QuestionStatus.ASKED and len(w.emails) == 1
