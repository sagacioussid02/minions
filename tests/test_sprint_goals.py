"""ten-sprint-plan task 6: settling the next sprint's goal."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from minions.goals.settle import (
    CTO,
    MANAGER,
    PE,
    PO,
    SPRINT_GOAL,
    GoalDeps,
    GoalInputs,
    Turn,
    answer_window,
    confirmed_text,
    draft_goal,
    ensure_next_goal,
    goal_for_planning,
)
from minions.goals.wiring import audit_line, merge_lines, sprint_rows
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.sweep import _adopt, _what_next
from minions.settings.model import Intent

NOW = datetime(2026, 12, 17, 9, tzinfo=UTC)


def _inputs(sprint: int = 5, **over: Any) -> GoalInputs:
    base: dict[str, Any] = {
        "project": "demo",
        "sprint": sprint,
        "milestone": "Billing: take payments",
        "dossier": ["Purpose: A recipe planner."],
        "audit": "Sprint 4 audit: met",
        "merges": ["PR #12 merged (feat/cart)"],
    }
    base.update(over)
    return GoalInputs(**base)


class Seats:
    """Replies per seat, in order; records the seats called."""

    def __init__(self, **replies: list[str]) -> None:
        self.replies = {k: list(v) for k, v in replies.items()}
        self.calls: list[str] = []

    def __call__(self, seat: str, messages: list[dict[str, str]]) -> str:
        self.calls.append(seat)
        return self.replies[seat].pop(0)


def _reply(goal: str, cites: list[str] | None = None) -> str:
    return json.dumps({"goal": goal, "why": "Billing is next.", "cites": cites or ["milestone"]})


class World:
    def __init__(
        self,
        sprints: list[tuple[int, str]],
        intent: Intent | None = None,
        call: Any = None,
    ) -> None:
        self.qs: list[QuestionRecord] = []
        self.turns: list[tuple[str, list[Turn]]] = []
        self.deps = GoalDeps(
            intent=lambda: intent,
            sprints=lambda: sprints,
            questions=lambda: list(self.qs),
            save_question=self._save,
            inputs=lambda n: _inputs(n),
            call=call,
            record_turns=lambda run_id, project, turns: self.turns.append((run_id, turns)),
            cadence=timedelta(days=7),
        )

    def _save(self, q: QuestionRecord) -> None:
        self.qs = [x for x in self.qs if x.id != q.id] + [q]


def test_answer_window_is_72_hours_or_half_the_cadence() -> None:
    assert answer_window(timedelta(days=7)) == timedelta(hours=72)
    assert answer_window(timedelta(days=2)) == timedelta(days=1)
    assert answer_window(None) == timedelta(hours=72)


def test_the_draft_must_cite_its_sources_one_retry() -> None:
    call = Seats(**{PO: [_reply("Take card payments", ["roadmap"]), _reply("Take card payments")]})
    d = draft_goal(_inputs(), call)
    assert d is not None and d.goal == "Take card payments" and d.cites == ["milestone"]
    assert call.calls == [PO, PO]
    bad = Seats(**{PO: [_reply("Ship by March"), _reply("", [])]})
    assert draft_goal(_inputs(), bad) is None
    nothing = GoalInputs(project="demo", sprint=5)
    assert draft_goal(nothing, Seats()) is None  # nothing to stand on: no call


def test_ensure_next_goal_asks_once_for_the_sprint_after_the_approved_one() -> None:
    w = World(
        [(3, "approved"), (4, "approved")], call=Seats(**{PO: [_reply("Take card payments")]})
    )
    assert ensure_next_goal("demo", w.deps, now=NOW, dry_run=True).startswith("would draft")
    out = ensure_next_goal("demo", w.deps, now=NOW, dry_run=False)
    assert out == "asked you to confirm the goal for sprint 5"
    q = w.qs[0]
    assert q.kind == SPRINT_GOAL and q.goal_sprint == 5 and q.default_answer == "Take card payments"
    assert q.decide_at == NOW + timedelta(hours=72) and "milestone" in (q.why or "")
    assert ensure_next_goal("demo", w.deps, now=NOW, dry_run=False).endswith("already asked")


def test_no_question_when_the_owner_set_the_goal_or_the_sprint_is_planned() -> None:
    owner = Intent.model_validate({"sprint_goals": [{"sprint": 5, "text": "Mine"}]})
    assert "you set the goal" in ensure_next_goal(
        "demo", World([(4, "approved")], intent=owner).deps, now=NOW, dry_run=False
    )
    assert "already planned" in ensure_next_goal(
        "demo", World([(4, "approved"), (5, "pending")]).deps, now=NOW, dry_run=False
    )
    assert "no approved sprint" in ensure_next_goal(
        "demo", World([(4, "pending")]).deps, now=NOW, dry_run=False
    )


def _asked(w: World, **over: Any) -> QuestionRecord:
    q = QuestionRecord(
        project="demo",
        asker_role=PO,
        asker_agent_id=f"{PO}@demo",
        target_role="operator",
        question="Is this the goal for sprint 5?",
        default_answer="Take card payments",
        kind=SPRINT_GOAL,
        goal_sprint=5,
        status=QuestionStatus.ASKED,
        created_at=NOW,
        decide_at=NOW + timedelta(hours=72),
    )
    for k, v in over.items():
        setattr(q, k, v)
    w.qs.append(q)
    return q


def test_the_owners_goal_is_used_word_for_word() -> None:
    owner = Intent.model_validate({"sprint_goals": [{"sprint": 5, "text": "Exactly my words"}]})
    g = goal_for_planning("demo", 5, World([], intent=owner).deps, now=NOW, dry_run=False)
    assert g is not None and (g.text, g.source) == ("Exactly my words", "owner")


def test_an_answer_confirms_yes_takes_the_default_an_edit_is_kept() -> None:
    w = World([])
    q = _asked(w, status=QuestionStatus.ANSWERED, answer="Yes")
    g = goal_for_planning("demo", 5, w.deps, now=NOW, dry_run=False)
    assert g is not None and (g.text, g.source) == ("Take card payments", "confirmed")
    q.answer = "Take card and bank payments"
    assert confirmed_text(q) == "Take card and bank payments"


def test_unanswered_the_three_seats_choose_and_the_manager_records_it() -> None:
    call = Seats(
        **{
            PO: [json.dumps({"goal": "Take card payments safely", "note": "n"})],
            CTO: ["not json"],
            PE: [json.dumps({"goal": "Take card payments behind a flag", "note": "low risk"})],
        }
    )
    w = World([], call=call)
    q = _asked(w)
    assert goal_for_planning("demo", 5, w.deps, now=NOW, dry_run=True) is None  # dry run: nothing
    g = goal_for_planning("demo", 5, w.deps, now=NOW, dry_run=False)
    assert g is not None
    assert (g.text, g.source) == ("Take card payments behind a flag", "unconfirmed")
    assert call.calls == [PO, CTO, PE]
    assert q.status is QuestionStatus.DECIDED and q.decided_by == "crew" and q.meeting_run_id
    _, turns = w.turns[0]
    assert [t.seat for t in turns] == [PO, CTO, PE, MANAGER]
    # Settled once: asked again, the stored decision is returned without a meeting.
    again = goal_for_planning("demo", 5, w.deps, now=NOW, dry_run=False)
    assert again is not None and again.source == "unconfirmed" and call.calls == [PO, CTO, PE]


def test_a_meeting_with_no_valid_goal_keeps_the_draft() -> None:
    call = Seats(**{PO: ["{}"], CTO: [json.dumps({"goal": "Finish by Q1 2027"})], PE: ["x"]})
    w = World([], call=call)
    _asked(w)
    g = goal_for_planning("demo", 5, w.deps, now=NOW, dry_run=False)
    assert g is not None and g.text == "Take card payments"


def test_the_sweep_asks_at_once_keeps_the_deadline_and_never_judges() -> None:
    w = World([])
    q = _asked(w, status=QuestionStatus.OPEN)
    deadline = q.decide_at
    from minions.questions.sweep import Clocks

    _adopt(q, NOW + timedelta(hours=1), Clocks())
    assert q.status is QuestionStatus.ASKED and q.decide_at == deadline
    assert "CTO, PO and PE choose the goal" in _what_next(q)


def test_wiring_helpers() -> None:
    class D:
        def __init__(self, n: int | None, status: str, summary: str = "plan") -> None:
            self.project, self.sprint_number, self.summary = "demo", n, summary
            self.status = type("S", (), {"value": status})()

    rows = sprint_rows(
        [D(3, "approved"), D(4, "pending", "[DRY RUN] plan"), D(None, "pending")], "demo"
    )
    assert rows == [(3, "approved")]

    class A:
        sprint_number, verdict = 4, "partly_met"
        reasons = [{"text": "2 of 3 items merged"}]

    assert audit_line(A()) == "Sprint 4 audit: partly_met (2 of 3 items merged)"

    class R:
        def __init__(self, n: int, state: str, tenant: str | None) -> None:
            self.pr_number, self.pr_state, self.tenant_id = n, state, tenant
            self.branch_name, self.merged_at, self.completed_at = f"b{n}", None, NOW

    lines = merge_lines([R(1, "merged", "t"), R(2, "open", "t"), R(3, "merged", "other")], "t")
    assert lines == ["PR #1 merged (b1)"]
