"""project-direction B3 phase 1: the crew drafts a direction and asks the owner."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from minions.direction.session import (
    CTO,
    MANAGER,
    PO,
    DirectionInputs,
    Turn,
    draft_direction,
    run_direction_draft,
    select_questions,
)
from minions.direction.store import DirectionStore
from minions.models.question import QuestionRecord
from tests.test_direction_model import body
from tests.test_plan_grounding import _profile

T = datetime(2026, 12, 17, 9, tzinfo=UTC)

PO_REPLY = json.dumps({"vision": "v", "goals": [], "outcomes": [], "questions": []})
CTO_REPLY = json.dumps({"technical_direction": [], "risks": [], "questions": []})


def manager(**over: Any) -> str:
    data = body(**over)
    data.pop("starts_at_sprint")
    data.setdefault(
        "questions",
        [
            {
                "asker_role": PO,
                "question": "Who is the first user?",
                "why": "w",
                "default_answer": "d",
            },
            {
                "asker_role": CTO,
                "question": "Keep zero dependencies?",
                "why": "w",
                "default_answer": "yes",
            },
        ],
    )
    return json.dumps(data)


class Script:
    """Replies per seat, in order; records what each seat was sent."""

    def __init__(self, *manager_replies: str) -> None:
        self.replies = {PO: [PO_REPLY], CTO: [CTO_REPLY], MANAGER: list(manager_replies)}
        self.sent: list[tuple[str, str]] = []

    def __call__(self, seat: str, messages: list[dict[str, str]]) -> str:
        self.sent.append((seat, messages[-1]["content"]))
        return self.replies[seat].pop(0)


def _inputs(**over: Any) -> DirectionInputs:
    base: dict[str, Any] = {
        "project": "demo-site",
        "starts_at_sprint": 4,
        "profile": _profile(has_tests=True, has_readme=True, has_ci=True, languages={"ts": 3}),
    }
    base.update(over)
    return DirectionInputs(**base)


def test_three_voices_then_one_direction_and_the_owners_questions() -> None:
    call = Script(manager())
    r = draft_direction(_inputs(), call)
    assert r.error is None and r.direction is not None
    assert r.direction.starts_at_sprint == 4
    assert [t.seat for t in r.turns] == [PO, CTO, MANAGER]
    assert [q.asker_role for q in r.questions] == [PO, CTO]
    assert "## The Product Owner's draft" in call.sent[1][1]  # the CTO reads the PO


def test_questions_are_capped_deduped_and_need_an_asker_why_and_default() -> None:
    raw = [
        {"asker_role": PO, "question": "Who is it for?", "why": "w", "default_answer": "d"},
        {"asker_role": PO, "question": "who is it FOR", "why": "w", "default_answer": "d"},
        {"asker_role": "intern", "question": "Q?", "why": "w", "default_answer": "d"},
        {"asker_role": CTO, "question": "No default?", "why": "w", "default_answer": ""},
        *[
            {"asker_role": MANAGER, "question": f"Q{i}?", "why": "w", "default_answer": "d"}
            for i in range(8)
        ],
    ]
    got = select_questions(raw)
    assert len(got) == 5
    assert got[0].question == "Who is it for?"
    assert all(q.asker_role in (PO, CTO, MANAGER) for q in got)


def test_an_invalid_draft_gets_one_retry() -> None:
    call = Script(manager(vision="Ship it by March."), manager())
    r = draft_direction(_inputs(), call)
    assert r.direction is not None
    assert [t.seat for t in r.turns].count(MANAGER) == 2
    assert "names sprints, not dates" in call.sent[-1][1]


def test_a_false_repo_claim_is_retried_then_dropped() -> None:
    false_vision = "The repo has no tests. A money library people trust."
    call = Script(manager(vision=false_vision), manager(vision=false_vision))
    r = draft_direction(_inputs(), call)
    assert "contradict the repo profile" in call.sent[-1][1]
    assert r.direction is not None
    assert "no tests" not in r.direction.vision
    assert r.dropped == ["a vision sentence"]


def test_a_false_claim_that_cannot_be_dropped_fails_the_draft() -> None:
    ms = body()["milestones"]
    ms[1] = {**ms[1], "theme": "Start from a clean slate"}
    call = Script(manager(milestones=ms), manager(milestones=ms))
    r = draft_direction(_inputs(), call)
    assert r.direction is None and r.error == "the draft still contradicts the repo"


def test_no_profile_means_no_claims_are_checked_or_made() -> None:
    assert "Unavailable" in _inputs(profile=None).context()


def _run(
    tmp_path: Path, call: Any, *, dry_run: bool = False
) -> tuple[str, DirectionStore, list[QuestionRecord], list[list[Turn]]]:
    directions = DirectionStore(tmp_path / "d.json")
    saved: list[QuestionRecord] = []
    turns: list[list[Turn]] = []
    out = run_direction_draft(
        tenant_id="t",
        inputs=_inputs(),
        call=call,
        directions=directions,
        save_question=saved.append,
        record_turns=lambda _run, _p, t: turns.append(t),
        now=T,
        dry_run=dry_run,
    )
    return out, directions, saved, turns


def test_a_dry_run_calls_no_model_and_writes_nothing(tmp_path: Path) -> None:
    call = Script()
    out, directions, saved, turns = _run(tmp_path, call, dry_run=True)
    assert out.startswith("would hold the direction meeting for demo-site (sprints 4 to 13)")
    assert call.sent == [] and saved == [] and turns == []
    assert directions.history("t", "demo-site") == []


def test_a_real_run_stores_the_draft_and_files_attributed_questions(tmp_path: Path) -> None:
    out, directions, saved, turns = _run(tmp_path, Script(manager()))
    assert out == "drafted direction v1 with 2 question(s)"
    (rec,) = directions.history("t", "demo-site")
    assert (
        rec.status == "draft" and rec.meeting_run_id and rec.meeting_run_id.startswith("direction-")
    )
    assert [q.asker_role for q in saved] == [PO, CTO]
    assert all(q.direction_id == str(rec.id) and q.why and q.default_answer for q in saved)
    assert saved[0].asker_agent_id == "product_owner@demo-site"
    assert len(turns[0]) == 3


def test_no_second_meeting_while_a_draft_is_in_flight(tmp_path: Path) -> None:
    directions = DirectionStore(tmp_path / "d.json")
    directions.create("t", "demo-site", draft_direction(_inputs(), Script(manager())).direction)  # type: ignore[arg-type]
    call = Script(manager())
    out = run_direction_draft(
        tenant_id="t", inputs=_inputs(), call=call, directions=directions,
        save_question=lambda _q: None, record_turns=None, now=T, dry_run=False,
    )  # fmt: skip
    assert out == "skipped: a direction is already in flight" and call.sent == []
