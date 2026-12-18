"""The direction meeting, phase 1: draft and ask (project-direction B3).

The Product Owner drafts the vision, goals and user outcomes; the CTO the
technical direction and risks, reading the PO; the Engineering Manager turns
both into three milestones over ten sprints and the next two sprints, and
keeps at most five questions for the owner. Each question says who asks,
why, and what the crew will assume without an answer.

The draft's claims about the repo are checked against the profile, like a
sprint plan's: a false one gets one corrective retry, then is dropped. The
model never sees a date it could promise; the model refuses dates anyway.

ten-sprint-plan D3: the meeting also reads the owner's intent and the
accepted dossier. With an intent, the owner's vision, targets and sprint
goals are fixed; without one, the Product Owner derives the goals from the
dossier and states each judgement as an assumption. An assumption about
monetization or personal use must name the dossier section or file it came
from, or it is corrected once and then dropped.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from minions.crews.plan_grounding import negative_claim_reasons
from minions.direction.model import (
    CONCRETE_SPRINTS,
    HORIZON_SPRINTS,
    MILESTONES,
    ProjectDirection,
)
from minions.direction.store import DirectionStoreLike, pending
from minions.models.question import QuestionRecord
from minions.onboarding.profile import ProjectProfile
from minions.runs.api import run_scope
from minions.runs.store import RunStoreLike
from minions.settings.model import Intent

PO, CTO, MANAGER = "product_owner", "cto", "manager"
SEATS = (PO, CTO, MANAGER)
MAX_QUESTIONS = 5

# (seat, messages) -> reply text
Call = Callable[[str, list[dict[str, str]]], str]


@dataclass
class Turn:
    seat: str
    content: str


@dataclass
class OwnerQuestion:
    asker_role: str
    question: str
    why: str
    default_answer: str


@dataclass
class DirectionInputs:
    project: str
    starts_at_sprint: int
    profile: ProjectProfile | None
    baseline: list[str] = field(default_factory=list)  # "when minions started" points
    changed: list[str] = field(default_factory=list)  # "what changed" points
    brief: list[str] = field(default_factory=list)  # the owner's onboarding brief
    recent_sprints: list[str] = field(default_factory=list)  # one line each, newest first
    current: ProjectDirection | None = None  # the approved direction, on a re-plan
    owner_reason: str | None = None  # why the owner rejected the last draft
    intent: Intent | None = None  # the owner's vision, targets and sprint goals
    dossier: list[str] = field(default_factory=list)  # "<Section>: <line>", accepted dossier

    @property
    def has_intent(self) -> bool:
        return self.intent is not None and not self.intent.is_empty

    def relative(self, sprint: int) -> int:
        """A sprint's number within this direction (1 is ``starts_at_sprint``)."""
        return sprint - self.starts_at_sprint + 1

    def context(self) -> str:
        parts = [f"Project: {self.project}"]
        if self.profile is not None:
            parts.append("## Repo profile (current facts)\n" + self.profile.to_planning_context())
        else:
            parts.append(
                "## Repo profile\nUnavailable: say nothing about what the repo has or lacks."
            )
        if self.has_intent and self.intent is not None:
            fixed = []
            if self.intent.vision:
                fixed.append(f"Vision: {self.intent.vision}")
            fixed += [f"Target: {t}" for t in self.intent.targets]
            fixed += [
                f"Sprint {g.sprint} (sprint {self.relative(g.sprint)} of this direction): {g.text}"
                for g in self.intent.sprint_goals
            ]
            parts.append("## The owner's intent (fixed)\n" + "\n".join(f"- {x}" for x in fixed))
        for title, lines in (
            ("When minions started", self.baseline),
            ("What merged work changed", self.changed),
            ("The owner's brief", self.brief),
            ("The dossier (cite a section by its name)", self.dossier),
            ("Recent sprints, newest first", self.recent_sprints),
        ):
            if lines:
                parts.append(f"## {title}\n" + "\n".join(f"- {x}" for x in lines))
        if self.current is not None:
            parts.append(
                "## The current direction (being re-planned)\n" + self.current.model_dump_json()
            )
        if self.owner_reason:
            parts.append(f"## The owner rejected the last draft because\n{self.owner_reason}")
        return "\n\n".join(parts)


@dataclass
class DraftResult:
    direction: ProjectDirection | None
    questions: list[OwnerQuestion]
    turns: list[Turn]
    dropped: list[str] = field(default_factory=list)  # false claims removed after the retry
    error: str | None = None


RULES = (
    f"A direction covers the next {HORIZON_SPRINTS} sprints, whatever a sprint's length. "
    "Name sprints by number only: never a date, a month, a quarter, or how long something "
    "takes. Say only what the repo profile supports about the code; when the profile does "
    "not say, do not claim it. Reply with JSON only."
)

PO_PROMPT = (
    "You are the Product Owner. Draft the product side of this project's direction: a "
    "vision of at most 3 sentences, 2 to 4 goals each with a check (how we will know), and "
    "the user outcomes that matter. If something only the owner can tell you would change "
    "the direction, propose a question with why you need it and the default you would "
    'assume. JSON: {"vision": "...", "goals": [{"text": "...", "check": "..."}], '
    '"outcomes": ["..."], "questions": [{"question": "...", "why": "...", "default_answer": "..."}]}'
)

CTO_PROMPT = (
    "You are the CTO. Read the Product Owner's draft. Give the technical direction that "
    "serves it: what to strengthen, what to avoid, and the risks. Propose questions for the "
    "owner only where the answer changes the technical path. "
    'JSON: {"technical_direction": ["..."], "risks": ["..."], '
    '"questions": [{"question": "...", "why": "...", "default_answer": "..."}]}'
)

MANAGER_PROMPT = (
    "You are the Engineering Manager. Turn the Product Owner's and the CTO's drafts into "
    f"one direction: exactly {MILESTONES} milestones covering relative sprints 1 to "
    f"{HORIZON_SPRINTS} in order with no gaps (e.g. [1,3], [4,7], [8,10]), each with a "
    f"name, a theme and outcomes; and concrete items for sprints 1 and 2 only "
    f"({CONCRETE_SPRINTS} sprints), each naming its milestone. Keep it realistic for a small "
    f"crew. Then choose at most {MAX_QUESTIONS} questions for the owner from the proposals: "
    "drop duplicates and anything the repo or the brief already answers. Keep who asked "
    f"({PO}, {CTO} or {MANAGER}). "
    'JSON: {"vision": "...", "goals": [{"text": "...", "check": "..."}], '
    '"milestones": [{"name": "...", "theme": "...", "sprints": [1, 3], "outcomes": ["..."]}], '
    '"next_sprints": [{"sprint": 1, "items": [{"title": "...", "kind": "feature", '
    '"milestone": "..."}]}, {"sprint": 2, "items": [...]}], '
    '"questions": [{"asker_role": "product_owner", "question": "...", "why": "...", '
    '"default_answer": "..."}]}'
)


# ten-sprint-plan D3: one of these is added to the Product Owner's and the
# Manager's instructions (the Manager builds the milestones).
INTENT_RULE = (
    "The owner's vision, targets and sprint goals are fixed: keep them as written. Build "
    "the milestones around them; milestone 1 must serve the owner's goal for sprint 1 of "
    "this direction."
)
NO_INTENT_RULE = (
    "The owner set no vision, targets or goals. Derive 2 to 4 goals from the dossier. Weigh "
    "whether the project can make money, whether it looks like a personal project, and what "
    "it does today. State each of those judgements as an assumption that names the dossier "
    'section or file it came from, e.g. {"text": "A personal tool, not a product '
    '(Purpose)"}. Put assumptions in "assumptions": [{"text": "..."}].'
)


def rule_for(inputs: DirectionInputs) -> str:
    return INTENT_RULE if inputs.has_intent else NO_INTENT_RULE


# Judgements the owner did not make: whether the project earns money, or is
# personal. Each must say where in the dossier it came from.
_JUDGEMENT = re.compile(
    r"monetiz|monetis|revenue|\bpaid\b|pricing|subscription|\bmoney\b|commercial|"
    r"\bcustomers?\b|business model|personal (?:project|use|tool)|hobby|side project|"
    r"for (?:my|him|her|them)sel(?:f|ves)|internal tool",
    re.IGNORECASE,
)
_PATH = re.compile(r"\b[\w./-]+\.[A-Za-z0-9]{1,6}\b")


def ungrounded_assumptions(d: ProjectDirection, inputs: DirectionInputs) -> list[str]:
    """Assumptions about monetization or personal use that name no source:
    a dossier section the meeting was given, or a file."""
    sections = [line.split(":", 1)[0].strip().lower() for line in inputs.dossier]
    out: list[str] = []
    for a in d.assumptions:
        if a.from_question or not _JUDGEMENT.search(a.text):
            continue
        low = a.text.lower()
        if any(s and s in low for s in sections) or _PATH.search(a.text):
            continue
        out.append(a.text)
    return out


def _json(raw: str) -> dict[str, Any]:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    data = json.loads(raw[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("the reply is not a JSON object")
    return data


def _messages(system: str, user: str, rule: str = "") -> list[dict[str, str]]:
    extra = f"\n\n{rule}" if rule else ""
    return [
        {"role": "system", "content": f"{system}{extra}\n\n{RULES}"},
        {"role": "user", "content": user},
    ]


def select_questions(raw: Any, allowed: tuple[str, ...] = SEATS) -> list[OwnerQuestion]:
    """At most five, each with an asker, a why and a default; duplicates dropped."""
    out: list[OwnerQuestion] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("asker_role") or "").strip()
        q = str(item.get("question") or "").strip()
        why = str(item.get("why") or "").strip()
        default = str(item.get("default_answer") or "").strip()
        key = re.sub(r"[^a-z0-9]+", " ", q.lower()).strip()
        if role not in allowed or not q or not why or not default or key in seen:
            continue
        seen.add(key)
        out.append(OwnerQuestion(role, q[:300], why[:300], default[:300]))
        if len(out) == MAX_QUESTIONS:
            break
    return out


def false_claims(d: ProjectDirection, profile: ProjectProfile | None) -> list[str]:
    """Sentences in the draft that the repo profile contradicts."""
    out: list[str] = []
    for text in d.texts():
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            for why in negative_claim_reasons(sentence, profile):
                out.append(f"{sentence.strip()[:120]!r}: {why}")
    return out


def drop_false_claims(
    d: ProjectDirection, profile: ProjectProfile | None
) -> tuple[ProjectDirection | None, list[str]]:
    """Remove what still contradicts the repo after the retry. Vision sentences,
    outcomes, assumptions and spare goals can go; a false milestone theme or
    item title cannot, so the draft fails instead."""
    if profile is None:
        return d, []
    dropped: list[str] = []

    def bad(text: str) -> bool:
        return bool(negative_claim_reasons(text, profile))

    data = d.model_dump()
    keep = [s for s in re.split(r"(?<=[.!?])\s+", d.vision.strip()) if s and not bad(s)]
    if len(keep) != len(re.split(r"(?<=[.!?])\s+", d.vision.strip())):
        dropped.append("a vision sentence")
    data["vision"] = " ".join(keep)
    goals = [g for g in data["goals"] if not (bad(g["text"]) or bad(g["check"]))]
    if len(goals) != len(data["goals"]):
        dropped.append("a goal")
    data["goals"] = goals
    for m in data["milestones"]:
        outcomes = [o for o in m["outcomes"] if not bad(o)]
        if len(outcomes) != len(m["outcomes"]):
            dropped.append(f"an outcome of {m['name']}")
        m["outcomes"] = outcomes
    data["assumptions"] = [a for a in data["assumptions"] if not bad(a["text"])]
    try:
        cleaned = ProjectDirection.model_validate(data)
    except ValidationError:
        return None, dropped
    if false_claims(cleaned, profile):
        return None, dropped
    return cleaned, dropped


def draft_direction(inputs: DirectionInputs, call: Call) -> DraftResult:
    """Run the three voices and the Manager's synthesis; one corrective retry."""
    ctx = inputs.context()
    rule = rule_for(inputs)
    turns: list[Turn] = []

    po_raw = call(PO, _messages(PO_PROMPT, ctx, rule))
    turns.append(Turn(PO, po_raw))
    cto_raw = call(CTO, _messages(CTO_PROMPT, f"{ctx}\n\n## The Product Owner's draft\n{po_raw}"))
    turns.append(Turn(CTO, cto_raw))
    proposals = f"{ctx}\n\n## The Product Owner's draft\n{po_raw}\n\n## The CTO's draft\n{cto_raw}"

    problem: str | None = None
    direction: ProjectDirection | None = None
    questions: list[OwnerQuestion] = []
    for attempt in range(2):
        user = (
            proposals
            if problem is None
            else f"{proposals}\n\n## Fix this and answer again\n{problem}"
        )
        raw = call(MANAGER, _messages(MANAGER_PROMPT, user, rule))
        turns.append(Turn(MANAGER, raw))
        try:
            data = _json(raw)
            questions = select_questions(data.pop("questions", []))
            data["starts_at_sprint"] = inputs.starts_at_sprint
            data.setdefault("assumptions", [])
            direction = ProjectDirection.model_validate(data)
        except (ValueError, ValidationError) as e:
            direction = None
            problem = f"The draft is not valid: {str(e)[:800]}"
            continue
        claims = false_claims(direction, inputs.profile)
        unsourced = ungrounded_assumptions(direction, inputs)
        if not claims and not unsourced:
            return DraftResult(direction, questions, turns)
        problems = []
        if claims:
            problems.append(
                "These claims contradict the repo profile; remove or correct them:\n"
                + "\n".join(f"- {c}" for c in claims)
            )
        if unsourced:
            problems.append(
                "These assumptions about money or personal use do not say where they came "
                "from; name the dossier section or file, or remove them:\n"
                + "\n".join(f"- {u}" for u in unsourced)
            )
        problem = "\n\n".join(problems)
        if attempt == 1:
            unsourced_dropped: list[str] = []
            if unsourced:
                keep = [a for a in direction.assumptions if a.text not in unsourced]
                direction = direction.model_copy(update={"assumptions": keep})
                unsourced_dropped = [f"an unsourced assumption: {u[:80]!r}" for u in unsourced]
            if not claims:
                return DraftResult(direction, questions, turns, unsourced_dropped)
            cleaned, dropped = drop_false_claims(direction, inputs.profile)
            if cleaned is None:
                return DraftResult(
                    None, [], turns, unsourced_dropped + dropped,
                    "the draft still contradicts the repo",
                )  # fmt: skip
            return DraftResult(cleaned, questions, turns, unsourced_dropped + dropped)
    return DraftResult(None, [], turns, error=problem or "no valid draft")


# ---- phase 1, end to end --------------------------------------------------------

RecordTurns = Callable[[str, str, list[Turn]], None]  # (run_id, project, turns)


def run_direction_draft(
    *,
    tenant_id: str,
    inputs: DirectionInputs,
    call: Call | None,
    directions: DirectionStoreLike,
    save_question: Callable[[QuestionRecord], None],
    record_turns: RecordTurns | None,
    now: datetime,
    dry_run: bool = True,
    run_store: RunStoreLike | None = None,
) -> str:
    """Hold the meeting, store the draft, file the owner's questions.

    With ``run_store`` the meeting is recorded as a ``direction`` run
    (openspec run-records task 4).

    Dry run: no model call, no draft, no question. Never a second draft
    while one is in flight for the project."""
    project = inputs.project
    if pending(directions.history(tenant_id, project)) is not None:
        return "skipped: a direction is already in flight"
    if dry_run or call is None:
        return (
            f"would hold the direction meeting for {project} "
            f"(sprints {inputs.starts_at_sprint} to {inputs.starts_at_sprint + HORIZON_SPRINTS - 1})"
        )
    if run_store is None:
        return _hold(tenant_id, inputs, call, directions, save_question, record_turns, now)
    with run_scope(
        "direction", f"Direction meeting for {project}", tenant_id=tenant_id,
        project=project, actor="manager", store=run_store,
    ) as run:  # fmt: skip
        out = _hold(tenant_id, inputs, call, directions, save_question, record_turns, now)
        if out.startswith("no draft"):
            run.fail("draft", "work", out[:300])
        else:
            run.note(out)
        return out


def _hold(
    tenant_id: str,
    inputs: DirectionInputs,
    call: Call,
    directions: DirectionStoreLike,
    save_question: Callable[[QuestionRecord], None],
    record_turns: RecordTurns | None,
    now: datetime,
) -> str:
    project = inputs.project
    result = draft_direction(inputs, call)
    run_id = f"direction-{project}-{now:%Y%m%d%H%M%S}"
    if record_turns is not None:
        try:
            record_turns(run_id, project, result.turns)
        except Exception:  # noqa: BLE001 - the draft is the record that matters
            pass
    if result.direction is None:
        return f"no draft: {result.error}"
    rec = directions.create(
        tenant_id, project, result.direction, status="draft", meeting_run_id=run_id, now=now
    )
    for q in result.questions:
        save_question(
            QuestionRecord(
                project=project,
                asker_role=q.asker_role,
                asker_agent_id=f"{q.asker_role}@{project}",
                target_role="operator",
                question=q.question,
                why=q.why,
                default_answer=q.default_answer,
                direction_id=str(rec.id),
                created_at=now,
            )
        )
    dropped = f"; dropped {len(result.dropped)} false claim(s)" if result.dropped else ""
    return f"drafted direction v{rec.version} with {len(result.questions)} question(s){dropped}"
