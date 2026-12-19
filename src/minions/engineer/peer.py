"""Peer review and design questions (engineer-loop D2).

A peer engineer reviews each PR when the team has two or more engineers. A
reviewer may raise a design question; it goes to the Principal Engineer as a
question that holds the PR (in ``on`` mode), and the PE's next pass answers it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from minions.team.seats import seat_id

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord, PRReviewerAssignment
    from minions.models.decision import Decision
    from minions.models.question import QuestionRecord
    from minions.questions.store_factory import QuestionStoreLike

logger = logging.getLogger(__name__)

PEER_ROLE = "peer_engineer"
DEFAULT = "The engineer keeps the current approach"

DesignAnswerer = Callable[["QuestionRecord", "Decision", "EngineerRunRecord"], "str | None"]


def _seat_index(agent_id: str | None) -> int:
    if not agent_id or "#" not in agent_id:
        return 0
    try:
        return int(agent_id.rsplit("#", 1)[1])
    except ValueError:
        return 0


def peer_seat(project: str, engineers: int, author: str | None) -> str | None:
    """The next engineer seat after the PR's author, or None for a team of one."""
    if engineers < 2:
        return None
    return seat_id("engineer", project, (_seat_index(author) + 1) % engineers)


def peer_reviewer(
    project: str, engineers: int, author: str | None, mode: str
) -> PRReviewerAssignment | None:
    """The peer pass. Its verdict counts only in ``on`` mode; otherwise it is
    posted and recorded as advisory."""
    from minions.crews.engineer_runs_store import PRReviewerAssignment

    seat = peer_seat(project, engineers, author)
    if seat is None or mode == "off":
        return None
    return PRReviewerAssignment(
        role=PEER_ROLE,
        agent_id=seat,
        display_name="Engineer (peer review)",
        advisory=mode != "on",
    )


def file_design_question(
    store: QuestionStoreLike,
    *,
    record: EngineerRunRecord,
    reviewer: PRReviewerAssignment,
    question: str,
    mode: str,
) -> QuestionRecord:
    """File the reviewer's design question to the Principal Engineer. It holds
    the PR only in ``on`` mode; in shadow it is asked and blocks nothing."""
    from minions.questions.ask import NOTHING, ask, blocks_pr
    from minions.questions.service import submit_question

    url = record.pr_url or ""
    q = ask(
        project=record.project,
        asker_role=reviewer.role,
        asker_agent_id=reviewer.agent_id,
        target_role="principal_engineer",
        question=question,
        why=f"{reviewer.display_name} raised it reviewing {url}; the design is the PE's call.",
        default=DEFAULT,
        blocks=blocks_pr(url) if mode == "on" and url else NOTHING,
        related_pr_url=url or None,
        related_decision_id=record.decision_id,
    )
    submit_question(q, store=store)
    record.design_question_ids.append(str(q.id))
    return q


def answer_design_questions(
    store: QuestionStoreLike,
    *,
    record: EngineerRunRecord,
    decision: Decision,
    answerer: DesignAnswerer,
) -> list[QuestionRecord]:
    """The PE's pass over the PR's open design questions. Each answer settles
    its question, which releases the hold. A question the PE cannot answer is
    left open: its default applies at the deadline."""
    from minions.questions.service import answer_question

    answered: list[QuestionRecord] = []
    for qid in record.design_question_ids:
        q = store.get(qid)
        if q is None or not q.live:
            continue
        try:
            text = answerer(q, decision, record)
        except Exception:  # noqa: BLE001 - unanswered, never crashes the sweep
            logger.warning("PE could not answer design question %s", qid, exc_info=True)
            continue
        if text and text.strip():
            answered.append(
                answer_question(
                    qid,
                    store=store,
                    answer=text.strip(),
                    answered_by=f"principal_engineer@{record.project}",
                )
            )
            record.design_answered_ids.append(qid)
    return answered


def answer_comment(q: QuestionRecord) -> str:
    return (
        "### Principal Engineer: design question\n\n"
        f"**Asked by** `{q.asker_agent_id}`: {q.question}\n\n"
        f"**Answer:** {q.answer}"
    )


def llm_answerer(api_key: str) -> DesignAnswerer:
    """The Principal Engineer answers from the decision's plan and the PR."""

    def _answer(q: QuestionRecord, decision: Decision, record: EngineerRunRecord) -> str | None:
        from crewai import Crew, Process, Task

        from minions.agents.roster import build_named_agent
        from minions.crews.factory import make_crewai_agent
        from minions.models.roles import Role

        agent = make_crewai_agent(
            build_named_agent(Role.PRINCIPAL, project=decision.project, manifest=None),
            api_key=api_key,
            max_tokens=800,
        )
        plan = (decision.diff_or_plan or "(no plan attached)")[:3000]
        task = Task(
            description=(
                f"A reviewer raised a design question on {record.pr_url}.\n\n"
                f"Question: {q.question}\n\nDecision: {decision.summary}\nPlan:\n{plan}\n\n"
                "Answer as the Principal Engineer in two to four sentences: the approach "
                "to take and why. If keeping the current approach is right, say so."
            ),
            agent=agent,
            expected_output="A short answer to the design question.",
        )
        crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
        return str(crew.kickoff()).strip() or None

    return _answer
