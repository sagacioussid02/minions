"""Settling the next sprint's goal (ten-sprint-plan D5).

1. The owner set a goal for the sprint: it is used word for word ("owner").
2. Otherwise, once sprint ``n`` is approved, the Product Owner drafts a goal
   for ``n + 1``. Each part of it cites where it came from: the direction's
   milestone, the accepted dossier, the last sprint audit, or recent merges.
   A ``sprint_goal`` question asks the owner to confirm or edit it, with the
   draft as its default and a deadline of 72 hours or half the planning
   cadence, whichever is sooner.
3. The owner answers: the goal is "confirmed" (their edit, word for word).
4. No answer by the deadline, or planning is due first: the CTO, PO and PE
   review the draft in one short meeting (transcript stored) and the Manager
   records their goal as "unconfirmed". Planning then holds no high-risk item.

The question never blocks: planning runs on whatever goal is settled when it
is due, and with none when there is none.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from minions.direction.model import has_date
from minions.models.question import LIVE_STATUSES, QuestionRecord, QuestionStatus
from minions.questions.view import capture_approval_revision
from minions.settings.model import Intent

GoalSource = Literal["owner", "confirmed", "unconfirmed"]
SPRINT_GOAL: Literal["sprint_goal"] = "sprint_goal"
PO, CTO, PE, MANAGER = "product_owner", "cto", "principal_engineer", "manager"
MEETING_SEATS = (PO, CTO, PE)
MAX_GOAL = 200
ANSWER_CAP = timedelta(hours=72)

# (seat, messages) -> reply text
Call = Callable[[str, list[dict[str, str]]], str]


@dataclass
class Turn:
    seat: str
    content: str


RecordTurns = Callable[[str, str, list[Turn]], None]  # (run_id, project, turns)


@dataclass
class SettledGoal:
    sprint: int
    text: str
    source: GoalSource
    question_id: str | None = None


@dataclass
class GoalInputs:
    """What a drafted goal may stand on; each part has a citation key."""

    project: str
    sprint: int
    milestone: str | None = None  # "name: theme; outcomes" for the sprint
    dossier: list[str] = field(default_factory=list)  # "<Section>: <line>"
    audit: str | None = None  # the last sprint audit's verdict and reasons
    merges: list[str] = field(default_factory=list)  # recent merged PR titles

    def sources(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if self.milestone:
            out["milestone"] = self.milestone
        for line in self.dossier:
            out[f"dossier:{line.split(':', 1)[0].strip()}"] = line
        if self.audit:
            out["audit"] = self.audit
        if self.merges:
            out["merges"] = "; ".join(self.merges[:8])
        return out

    def context(self) -> str:
        lines = [f"Project: {self.project}. The goal is for sprint {self.sprint}."]
        for key, text in self.sources().items():
            lines.append(f"[{key}] {text}")
        return "\n".join(lines)


@dataclass
class Draft:
    goal: str
    why: str
    cites: list[str]


def answer_window(cadence: timedelta | None) -> timedelta:
    """72 hours, or half the planning cadence when that is sooner."""
    if cadence is None or cadence <= timedelta(0):
        return ANSWER_CAP
    return min(ANSWER_CAP, cadence / 2)


def _json(raw: str) -> dict[str, Any]:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    data = json.loads(raw[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("the reply is not a JSON object")
    return data


def _goal_problem(goal: str) -> str | None:
    if not goal:
        return "the goal is empty"
    if len(goal) > MAX_GOAL:
        return f"the goal is longer than {MAX_GOAL} characters"
    if has_date(goal):
        return "the goal names a date; name sprints, not dates"
    return None


DRAFT_PROMPT = (
    "You are the Product Owner. Draft one goal for the sprint named below, in one sentence "
    f"of at most {MAX_GOAL} characters, low to medium risk, with no date. Stand only on the "
    "sources listed, each shown as [key] text, and cite every source the goal uses by its key. "
    'Reply with JSON only: {"goal": "...", "why": "one sentence for the owner", '
    '"cites": ["milestone", "dossier:Purpose", "audit", "merges"]}'
)


def draft_goal(inputs: GoalInputs, call: Call) -> Draft | None:
    """The PO's draft; one corrective retry; None when it stays ungrounded."""
    allowed = inputs.sources()
    if not allowed:
        return None
    problem: str | None = None
    for _ in range(2):
        user = inputs.context() + (f"\n\nFix this and answer again: {problem}" if problem else "")
        raw = call(
            PO, [{"role": "system", "content": DRAFT_PROMPT}, {"role": "user", "content": user}]
        )
        try:
            data = _json(raw)
        except ValueError as e:
            problem = str(e)
            continue
        goal = str(data.get("goal") or "").strip()
        why = str(data.get("why") or "").strip()[:300]
        cites = [str(c).strip() for c in data.get("cites") or [] if str(c).strip()]
        problem = _goal_problem(goal)
        if problem is None and not cites:
            problem = "cite at least one source by its key"
        if problem is None and (unknown := [c for c in cites if c not in allowed]):
            problem = f"these citations are not among the sources: {', '.join(unknown)}"
        if problem is None:
            return Draft(goal, why or "Drafted from the sources cited.", cites)
    return None


def goal_question(
    project: str, sprint: int, draft: Draft, *, now: datetime, cadence: timedelta | None
) -> QuestionRecord:
    """The owner's question: confirm or edit, with the draft as the default."""
    cited = ", ".join(draft.cites)
    from minions.questions.ask import ask, blocks_sprint_goal

    return ask(
        project=project,
        asker_role=PO,
        question=f'Is this the goal for sprint {sprint}? "{draft.goal}" Reply to confirm, or '
        "write the goal you want.",
        why=f"{draft.why} (from: {cited})",
        default=draft.goal,
        blocks=blocks_sprint_goal(sprint),
        kind=SPRINT_GOAL,
        goal_sprint=sprint,
        created_at=now,
        decide_at=now + answer_window(cadence),
    )


def goal_questions(questions: list[QuestionRecord], sprint: int) -> list[QuestionRecord]:
    """This sprint's goal questions, newest first."""
    mine = [q for q in questions if q.kind == SPRINT_GOAL and q.goal_sprint == sprint]
    return sorted(mine, key=lambda q: q.created_at, reverse=True)


_CONFIRM = re.compile(
    r"^\s*(?:y|yes|yep|ok|okay|confirm(?:ed)?|approved?|agreed?|sounds good|looks good|lgtm|"
    r"go ahead|fine|correct|sure)\s*[.!]*\s*$",
    re.IGNORECASE,
)


def confirmed_text(q: QuestionRecord) -> str:
    """The owner's answer as the goal: a plain "yes" confirms the default;
    anything else is their goal, word for word."""
    answer = (q.answer or "").strip()
    if not answer or _CONFIRM.match(answer):
        return (q.default_answer or "").strip()
    return answer


# ---- the three-seat meeting ------------------------------------------------------

MEETING_PROMPT = (
    "You are the {title} in a short meeting on the goal for sprint {sprint}. The owner did not "
    "confirm the drafted goal. Review it against the sources and what the others said, and "
    f"return the goal the sprint should have: one sentence, at most {MAX_GOAL} characters, low to "
    "medium risk only, no date, standing only on the sources. Reply with JSON only: "
    '{{"goal": "...", "note": "one sentence on why"}}'
)
TITLES = {PO: "Product Owner", CTO: "CTO", PE: "Principal Engineer"}


def run_goal_meeting(
    q: QuestionRecord, inputs: GoalInputs, call: Call, *, recorder: str = MANAGER
) -> tuple[str, list[Turn]]:
    """The CTO, PO and PE each review the draft in turn; the last valid goal
    stands (the draft itself when none is valid). Returns (goal, turns)."""
    goal = (q.default_answer or "").strip()
    turns: list[Turn] = []
    said: list[str] = []
    for seat in MEETING_SEATS:
        system = MEETING_PROMPT.format(title=TITLES[seat], sprint=q.goal_sprint)
        user = f"{inputs.context()}\n\nThe drafted goal: {goal}"
        if said:
            user += "\n\nSaid so far:\n" + "\n".join(said)
        try:
            raw = call(
                seat, [{"role": "system", "content": system}, {"role": "user", "content": user}]
            )
        except Exception as e:  # noqa: BLE001 - a seat that fails keeps the goal as it stands
            raw = f'{{"goal": "", "note": "no reply ({type(e).__name__})"}}'
        turns.append(Turn(seat, raw))
        try:
            data = _json(raw)
        except ValueError:
            continue
        proposed = str(data.get("goal") or "").strip()
        note = str(data.get("note") or "").strip()[:200]
        if _goal_problem(proposed) is None:
            goal = proposed
        said.append(f"{TITLES[seat]}: {proposed or goal} ({note})")
    # The Manager records the goal; a team without one has the PE do it.
    turns.append(Turn(recorder, json.dumps({"recorded_goal": goal})))
    return goal, turns


# ---- entry points ----------------------------------------------------------------


@dataclass
class GoalDeps:
    intent: Callable[[], Intent | None]
    # (sprint_number, status) for the project's sprint plans (no dry runs).
    sprints: Callable[[], list[tuple[int, str]]]
    questions: Callable[[], list[QuestionRecord]]
    save_question: Callable[[QuestionRecord], None]
    inputs: Callable[[int], GoalInputs]
    call: Call | None
    record_turns: RecordTurns | None = None
    cadence: timedelta | None = timedelta(days=7)
    # Who records the settled goal (team-presets D3).
    recorder: str = MANAGER


def ensure_next_goal(project: str, deps: GoalDeps, *, now: datetime, dry_run: bool = True) -> str:
    """Once the newest sprint is approved, draft and ask the next sprint's goal
    (D5 step 2). Idempotent: one question per sprint."""
    sprints = deps.sprints()
    approved = [n for n, status in sprints if status == "approved"]
    if not approved:
        return "skipped: no approved sprint"
    target = max(approved) + 1
    if any(n >= target for n, _ in sprints):
        return f"skipped: sprint {target} is already planned"
    intent = deps.intent()
    if intent is not None and intent.goal_for(target) is not None:
        return f"skipped: you set the goal for sprint {target}"
    if goal_questions(deps.questions(), target):
        return f"skipped: the goal for sprint {target} is already asked"
    if dry_run or deps.call is None:
        return f"would draft the goal for sprint {target} and ask you to confirm it"
    inputs = deps.inputs(target)
    draft = draft_goal(inputs, deps.call)
    if draft is None:
        return f"no goal drafted for sprint {target}: nothing grounded to stand on"
    deps.save_question(goal_question(project, target, draft, now=now, cadence=deps.cadence))
    return f"asked you to confirm the goal for sprint {target}"


def goal_for_planning(
    project: str, sprint: int, deps: GoalDeps, *, now: datetime, dry_run: bool = True
) -> SettledGoal | None:
    """The settled goal for ``sprint`` when planning is due (D5 steps 1, 3, 4).

    An unanswered question is settled now by the three-seat meeting (it
    never blocks planning); in a dry run nothing is settled."""
    intent = deps.intent()
    owner = intent.goal_for(sprint) if intent is not None else None
    if owner is not None:
        return SettledGoal(sprint, owner.text, "owner")
    asked = goal_questions(deps.questions(), sprint)
    if not asked:
        return None
    q = asked[0]
    qid = str(q.id)
    if q.status is QuestionStatus.ANSWERED and (text := confirmed_text(q)):
        return SettledGoal(sprint, text[:MAX_GOAL], "confirmed", qid)
    if q.status is QuestionStatus.DECIDED and q.decision:
        return SettledGoal(sprint, q.decision, "unconfirmed", qid)
    if q.status not in LIVE_STATUSES or dry_run or deps.call is None:
        return None
    goal, turns = run_goal_meeting(q, deps.inputs(sprint), deps.call, recorder=deps.recorder)
    run_id = f"sprint-goal-{project}-{sprint}-{now:%Y%m%d%H%M%S}"
    if deps.record_turns is not None:
        try:
            deps.record_turns(run_id, project, turns)
        except Exception:  # noqa: BLE001 - the goal is the record that matters
            pass
    q.status = QuestionStatus.DECIDED
    q.decision = goal
    q.decided_by = "crew"
    # PR 5 task 4: freeze the approval revision at settle time.
    q.approval_stale_reason = None
    capture_approval_revision(q)
    q.decision_rationale = "Not confirmed: chosen by the CTO, PO and PE"
    q.meeting_run_id = run_id
    q.meeting_at = now
    deps.save_question(q)
    return SettledGoal(sprint, goal, "unconfirmed", qid)
