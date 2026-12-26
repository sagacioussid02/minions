"""The owner's answer to a merge ask is carried out (beta design rule R6).

Dec 25: the owner of ts-tally answered nothing on PR #5's merge ask, because
nothing would have happened if they had. The PR claimed to stop losing
remainder cents and didn't, and the only way to say "not like this" was a
GitHub review on a repo the owner may not even be able to review on. A
ruling with no executor is prose.

Now an answered ``merge_pr`` question does one of three things:

* **changes** (any written answer that isn't a plain yes or a close): the
  owner's words are posted on the PR, the crew's verdict on this head becomes
  "changes requested", and the repair counters reset, so the hosted repair
  loop takes the PR up in the same pass with the owner's words as binding
  feedback (``owner_feedback`` is put in the repair's plan, too);
* **close**: the PR is closed with a comment;
* **yes / merge**: nothing here. The owner merges from GitHub or HQ; this
  module never merges anything;
* **hold** (a bare "no", "not yet", "leave it"): nothing either, because it
  gives the crew nothing to fix. The PR stays open for the owner.

An answer about an older head is not carried out: the ask is withdrawn, and
the next review pass asks again about the head as it is.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel

from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.merge_ask import CONTEXT_PREFIX, MERGE_ASK

logger = logging.getLogger(__name__)

MergeAnswer = Literal["merge", "changes", "close", "hold"]

_YES = re.compile(
    r"^\s*(?:yes|yep|y|ok|okay|lgtm|approved?|merge(?: it)?|ship it|go ahead"
    r"|looks good(?: to me)?|i(?:'ll| will) merge(?: it)?)\s*[.!]*\s*$",
    re.IGNORECASE,
)
_HOLD = re.compile(
    r"^\s*(?:no|nope|not yet|wait|hold(?: it| off)?|later|leave it(?: open)?)\s*[.!]*\s*$",
    re.IGNORECASE,
)
_CLOSE = re.compile(
    r"^\s*(?:close|close it|close the pr|close this(?: pr)?|abandon(?: it)?|drop it)\s*[.!]*\s*$",
    re.IGNORECASE,
)


def parse_merge_answer(text: str | None) -> MergeAnswer | None:
    """What the owner's answer asks for. None for an empty answer.

    Only a short, plain yes is a yes and only a short, plain close is a
    close: anything else the owner wrote is feedback for the crew, because
    misreading feedback as a yes would leave the PR waiting with nobody
    working on it, and misreading it as a close would throw the work away.
    """
    if text is None or not text.strip():
        return None
    if _YES.match(text):
        return "merge"
    if _CLOSE.match(text):
        return "close"
    if _HOLD.match(text):
        return "hold"
    return "changes"


class MergeAnswerOutcome(BaseModel):
    question_id: str
    project: str
    pr_number: int | None = None
    action: MergeAnswer | None = None
    status: Literal["applied", "skipped", "withdrawn", "error"]
    reason: str = ""


class _QuestionStore(Protocol):
    def list_all(self) -> list[QuestionRecord]: ...

    def save(self, record: QuestionRecord) -> Any: ...


class _RunStore(Protocol):
    def update(self, record: EngineerRunRecord) -> Any: ...


def _head_of_ask(q: QuestionRecord) -> str | None:
    ctx = q.context or ""
    return ctx[len(CONTEXT_PREFIX) :] if ctx.startswith(CONTEXT_PREFIX) else None


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line.strip() else ">" for line in text.strip().splitlines())


def apply_merge_answers(
    *,
    tenant_id: str,
    records: list[EngineerRunRecord],
    questions_store: _QuestionStore,
    engineer_runs_store: _RunStore,
    open_github: Callable[[str], Any],
    now: datetime | None = None,
    dry_run: bool = False,
) -> list[MergeAnswerOutcome]:
    """Carry out every answered merge ask of the tenant's open PRs once.

    ``open_github(project)`` returns a GitHub client for the project's repo
    (a context manager), or None.
    """
    now = now or datetime.now(tz=UTC)
    by_url = {
        r.pr_url: r
        for r in records
        if r.tenant_id == tenant_id
        and r.pr_url
        and r.pr_number is not None
        and r.pr_state in (None, "open")
        and r.repair_of_decision_id is None
    }
    outcomes: list[MergeAnswerOutcome] = []
    try:
        questions = list(questions_store.list_all())
    except Exception:  # noqa: BLE001 - an unreadable store carries out nothing
        logger.warning("could not read questions for merge answers", exc_info=True)
        return outcomes
    for q in questions:
        if q.kind != MERGE_ASK or q.status is not QuestionStatus.ANSWERED:
            continue
        rec = by_url.get(q.related_pr_url) if q.related_pr_url else None
        if rec is None:
            continue
        qid = str(q.id)
        if rec.merge_answer_applied_question_id == qid:
            continue

        def out(
            status: Any,
            reason: str,
            action: MergeAnswer | None = None,
            *,
            _r: EngineerRunRecord = rec,
            _q: str = qid,
        ) -> None:
            outcomes.append(
                MergeAnswerOutcome(
                    question_id=_q,
                    project=_r.project,
                    pr_number=_r.pr_number,
                    action=action,
                    status=status,
                    reason=reason,
                )
            )

        action = parse_merge_answer(q.answer)
        if action in (None, "merge", "hold"):
            why = {
                None: "no answer text",
                "merge": "a yes is the owner's to merge",
                "hold": "the owner is holding it; nothing to fix",
            }[action]
            out("skipped", why, action)
            continue
        number = rec.pr_number
        assert number is not None
        try:
            gh = open_github(rec.project)
            if gh is None:
                out("error", "no GitHub client", action)
                continue
            with gh:
                head = str(gh.get_pull_request(number).head_sha or "")
                asked = _head_of_ask(q)
                if not head or (
                    asked and not head.startswith(asked) and not asked.startswith(head)
                ):
                    if not dry_run:
                        q.status = QuestionStatus.WITHDRAWN
                        q.withdrawn_reason = (
                            "the PR has a new head since you answered; the crew asks again"
                        )
                        questions_store.save(q)
                    out("withdrawn", "the PR head moved since the answer", action)
                    continue
                if dry_run:
                    out("applied", f"would apply {action}", action)
                    continue
                answer = (q.answer or "").strip()
                if action == "close":
                    gh.comment_on_pull_request(
                        number=number,
                        body="🗂️ **Closed at the owner's request**\n\n"
                        "The owner answered the merge ask in HQ:\n\n" + _quote(answer),
                    )
                    gh.close_pull_request(number=number)
                    rec.pr_state = "closed"
                else:
                    gh.comment_on_pull_request(
                        number=number,
                        body="🗣️ **The owner asked for changes**\n\n"
                        "The owner answered the merge ask in HQ. The crew repairs this PR "
                        "on its branch and addresses every point:\n\n" + _quote(answer),
                    )
                    rec.review_status = "changes_requested"
                    rec.reviewed_head_sha = head
                    rec.owner_feedback = answer
                    rec.followup_attempts = 0
                    rec.review_round = 0
                    rec.escalated_question_id = None
                    rec.escalated_at_head = None
            rec.merge_answer_applied_question_id = qid
            rec.merge_answer_applied_at = now
            engineer_runs_store.update(rec)
            out("applied", action, action)
        except Exception as e:  # noqa: BLE001 - one PR never stops the pass
            logger.warning("merge answer for %s failed: %s", rec.pr_url, e)
            out("error", f"{type(e).__name__}: {e}"[:300], action)
    return outcomes


__all__ = ["MergeAnswerOutcome", "apply_merge_answers", "parse_merge_answer"]
