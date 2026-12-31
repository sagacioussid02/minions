"""The Principal Engineer's weekly architecture pass (leadership-kpis D4).

At most one pass a week per project, and none while a suggestion is still
open. The model returns nothing or one suggestion; it is dropped unless every
file it names exists in the repo. A kept one is filed as a question to the
owner that blocks nothing, with the default "not now". The pass is a dry run
(no model call, nothing written) unless ``MINIONS_PE_SUGGESTIONS=on``.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from typing import Any

from minions.models.question import QuestionRecord
from minions.questions.ask import NOTHING, ask
from minions.questions.store_factory import QuestionStoreLike
from minions.suggestions.model import (
    WEEKLY,
    PassRecord,
    is_accepted,
    missing_files,
    parse_reply,
    question_text,
)
from minions.suggestions.store import PassStoreLike

logger = logging.getLogger(__name__)
Call = Callable[[list[dict[str, str]]], str]
DEFAULT = "Not now: the crew does not act on it."
ANSWER_WINDOW = timedelta(days=7)
ACCEPTED_FOR = timedelta(days=28)  # how long an accepted suggestion steers planning

_SYSTEM = (
    "You are the Principal Engineer. Once a week you may suggest ONE change to the project's "
    "design or architecture to its owner, only when the evidence below shows a real problem. "
    "Most weeks there is nothing to suggest: reply with the single word null. Never suggest "
    "work that is already planned or only adds features. Reply with JSON only: "
    '{"problem": "...", "proposal": "...", "why": "...", "files": ["paths that exist in the '
    'repository file list below"]}. Every file must be copied exactly from that list.'
)


def mode_on() -> bool:
    return (os.environ.get("MINIONS_PE_SUGGESTIONS") or "").strip().lower() == "on"


def build_messages(
    *, project: str, kpi_lines: list[str], recent_paths: list[str], repo_paths: Collection[str]
) -> list[dict[str, str]]:
    files = sorted(repo_paths)[:400]
    body = (
        f"Project: {project}\n\nKPIs (14 days):\n" + ("\n".join(f"- {k}" for k in kpi_lines) or "- none")
        + "\n\nFiles changed by recent merged PRs:\n" + ("\n".join(f"- {p}" for p in recent_paths[:60]) or "- none")
        + "\n\nRepository file list:\n" + "\n".join(files)
    )  # fmt: skip
    return [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": body}]


def open_suggestion(questions: QuestionStoreLike, project: str) -> QuestionRecord | None:
    from minions.models.question import LIVE_STATUSES

    for s in LIVE_STATUSES:
        for q in questions.list_by_status(s):
            if q.project == project and q.kind == "architecture":
                return q
    return None


def run_pass(
    *,
    tenant_id: str,
    project: str,
    call: Call,
    repo_paths: Collection[str],
    kpi_lines: list[str],
    recent_paths: list[str],
    passes: PassStoreLike,
    questions: QuestionStoreLike,
    now: datetime,
) -> str:
    """One pass. Returns what happened, in a few words (for the sweep's log)."""
    last = passes.last(tenant_id, project)
    if last is not None and now - last.ran_at < timedelta(days=WEEKLY):
        return "not due"
    if open_suggestion(questions, project) is not None:
        return "one is still open"

    def record(outcome: Any, reason: str | None = None, qid: Any = None) -> None:
        passes.add(PassRecord(tenant_id=tenant_id, project=project, ran_at=now, outcome=outcome,
                              reason=reason, question_id=qid))  # fmt: skip

    reply = call(build_messages(project=project, kpi_lines=kpi_lines, recent_paths=recent_paths,
                                repo_paths=repo_paths))  # fmt: skip
    s = parse_reply(reply)
    if s is None:
        record("none")
        return "nothing to suggest"
    absent = missing_files(s, repo_paths)
    if absent:
        record("dropped", "names files that do not exist: " + ", ".join(absent[:5]))
        return "dropped: ungrounded"
    q = ask(
        project=project, asker_role="principal_engineer", question=question_text(s), why=s.why,
        default=DEFAULT, blocks=NOTHING, kind="architecture", context="Files: " + ", ".join(s.files),
        created_at=now,
    )  # fmt: skip
    questions.save(q)
    record("suggested", qid=q.id)
    return "suggested"


def accepted_note(questions: QuestionStoreLike, project: str, now: datetime) -> str:
    """Planning input: suggestions the owner accepted in the last 28 days."""
    from minions.models.question import QuestionStatus

    lines = [
        f"- {q.question.split('Proposal: ', 1)[-1].split(' Reply ', 1)[0]} ({q.context or ''})"
        for q in questions.list_by_status(QuestionStatus.ANSWERED)
        if q.project == project and q.kind == "architecture" and is_accepted(q.answer)
        and q.answered_at is not None and now - q.answered_at <= ACCEPTED_FOR
    ]  # fmt: skip
    if not lines:
        return ""
    return (
        "\n\n## Architecture changes the owner accepted\n"
        "The owner accepted these suggestions from the Principal Engineer. Plan work toward "
        "them where it fits this sprint's goal; do not drop the sprint goal for them.\n"
        + "\n".join(lines)
    )
