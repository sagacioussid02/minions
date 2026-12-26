"""Rulings are actions (beta R6).

When a crew PR uses up its repair attempts, the fix loop escalates it with a
question and stops touching the PR until the escalation is answered. Before
this module nothing read the answer: the PO's decision or the owner's reply
was stored as prose, ``escalated_question_id`` was never cleared, and the PR
sat there forever (wordtally #5).

``apply_pr_rulings`` runs in the tenant ``pr_review`` job, before the repair
queue. For each escalated open PR it reads the escalation's answer and
carries it out:

* ``another_round`` — the repair counters reset and the escalation clears, so
  the repair loop takes the PR up again. The crew may grant this once per PR;
  a second crew grant goes back to the owner instead.
* ``close`` — the PR is closed with a comment and the run is marked closed.
* ``leave`` — nothing changes; the PR stays open for the owner, who merges or
  closes it by hand.

An owner's answer that names none of these, or names more than one, is put
back to the owner with a note saying what the worker can do. Nothing here
ever merges or approves anything.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from minions.models.question import QuestionRecord, QuestionStatus

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord
    from minions.github.client import GitHubClient
    from minions.models.manifest import Manifest
    from minions.questions.store_factory import QuestionStoreLike

logger = logging.getLogger(__name__)

PrAction = Literal["another_round", "close", "leave"]
PR_ACTIONS: tuple[PrAction, ...] = ("another_round", "close", "leave")

# The crew may grant one extra round per PR; after that only the owner can.
CREW_ROUNDS_PER_PR = 1

RulingStatus = Literal["applied", "waiting", "reasked", "error"]

_ALIASES: dict[str, PrAction] = {
    "another_round": "another_round",
    "another round": "another_round",
    "another review round": "another_round",
    "retry": "another_round",
    "reset": "another_round",
    "close": "close",
    "close_pr": "close",
    "leave": "leave",
    "leave_open": "leave",
    "keep_open": "leave",
}

_ANOTHER = re.compile(
    r"\b(reset|retry|try again|another (?:fix |repair |review )?(?:round|try|attempt)"
    r"|one more (?:round|try|attempt|fix)"
    # Dec 26, AaaG #32: "Make the changes then and merge it then".
    r"|make (?:the |these |those )?(?:changes|fixes)"
    r"|fix the (?:issues|comments|review)"
    r"|address (?:the |these |those )?(?:comments|changes|review|feedback))\b",
    re.IGNORECASE,
)
_CLOSE = re.compile(
    r"(?:^\s*close\b|\bclose (?:it|the pr|this pr|this|that pr|the pull request)\b"
    r"|\babandon\b|\bclosed (?:it|this|that)\b)",
    re.IGNORECASE,
)
_LEAVE = re.compile(
    r"\b(leave it|leave the pr|keep (?:it )?open|i'?ll (?:merge|fix|handle|look)"
    r"|merge (?:it )?(?:myself|manually|by hand)|let me (?:merge|fix|handle))\b",
    re.IGNORECASE,
)
_INSTRUCTION = re.compile(
    r"\b(fix|fixes|change|update|upgrade|bump|address|resolve|patch|remove|rename)\b",
    re.IGNORECASE,
)
_NEGATED = re.compile(r"\b(?:don'?t|do not|never|no)\s+\w+", re.IGNORECASE)


def normalize_pr_action(value: Any) -> PrAction | None:
    """The action a model wrote, or None for anything else."""
    if value is None:
        return None
    key = str(value).strip().lower().replace("-", "_")
    return _ALIASES.get(key) or _ALIASES.get(key.replace("_", " "))


def parse_pr_action(text: str | None) -> PrAction | None:
    """The action a written answer asks for; None when unclear or several."""
    if not text:
        return None
    plain = _NEGATED.sub(" ", text)
    patterns: tuple[tuple[PrAction, re.Pattern[str]], ...] = (
        ("another_round", _ANOTHER),
        ("close", _CLOSE),
        ("leave", _LEAVE),
    )
    found = [action for action, pattern in patterns if pattern.search(plain)]
    return found[0] if len(found) == 1 else None


def parse_owner_answer(text: str | None) -> PrAction | None:
    """An owner's written answer: an action it names, or, when it names none
    but says what to fix (Dec 26, twin #120: "Security scan is failing so
    you need to fix that first"), another round with their words as the
    repair's brief. A crew decision never takes this reading."""
    action = parse_pr_action(text)
    if action is not None or not text:
        return action
    plain = _NEGATED.sub(" ", text)
    if any(p.search(plain) for p in (_ANOTHER, _CLOSE, _LEAVE)):
        return None  # several actions named: unclear
    return "another_round" if _INSTRUCTION.search(plain) else None


def ruling_of(q: QuestionRecord) -> tuple[PrAction | None, str]:
    """(action, who) for a settled escalation; (None, "") while it waits."""
    if q.status is QuestionStatus.DECIDED:
        action = normalize_pr_action(q.pr_action) or parse_pr_action(q.decision)
        return action, "crew"
    if q.status is QuestionStatus.ANSWERED:
        return parse_owner_answer(q.answer), "owner"
    if q.status is QuestionStatus.DROPPED:
        # High risk, owner silent: nothing merges and the PR stays open.
        return "leave", "crew"
    if q.status is QuestionStatus.ASKED and q.recommendation == _UNCLEAR:
        # An answer an earlier sweep couldn't read and put back to the owner.
        # Read it again, so a reading added since (AaaG #32, Dec 26: "make the
        # changes then merge it") applies without the owner answering twice.
        action = parse_owner_answer(q.answer)
        if action is not None:
            return action, "owner"
    return None, ""


class RulingOutcome(BaseModel):
    decision_id: str
    project: str
    pr_number: int | None = None
    question_id: str
    status: RulingStatus
    action: PrAction | None = None
    by: str = ""
    reason: str = ""


_UNCLEAR = (
    "I couldn't tell from your answer what to do with this pull request. Reply "
    "with one of: 'another round' (one more automatic fix), 'close it', or "
    "'leave it' (you'll merge or fix it yourself)."
)
_CREW_LIMIT = (
    "The crew already gave this pull request one extra repair round and it still "
    "didn't pass. Should it get another round, be closed, or be left for you?"
)


_MOVED = (
    "The pull request changed after this was decided (it's now at {head}). "
    "Should it get another repair round, be closed, or be left for you?"
)


def _head_moved(
    record: EngineerRunRecord,
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
) -> str | None:
    """The PR's current head when it differs from the escalated one."""
    pinned = record.escalated_at_head
    if not pinned or manifest is None or record.pr_number is None:
        return None
    github = open_github(manifest)
    if github is None:
        return None
    head: str | None = None
    with suppress(Exception), github:
        head = github.get_pull_request(record.pr_number).head_sha
    return head if head and head != pinned else None


def _same_text(a: str | None, b: str | None) -> bool:
    def norm(t: str | None) -> str:
        return re.sub(r"\W+", " ", (t or "").lower()).strip()

    return bool(norm(a)) and norm(a) == norm(b)


def _defers_to_po(q: QuestionRecord) -> bool:
    """The owner answered with the question's default, which leaves the
    decision to the Product Owner. Also true for such an answer that an
    earlier sweep put back to the owner as unclear."""
    if not _same_text(q.answer, q.default_answer):
        return False
    if q.status is QuestionStatus.ANSWERED:
        return True
    return q.status is QuestionStatus.ASKED and q.recommendation == _UNCLEAR


def _reask(q: QuestionRecord, *, reason: str, now: datetime) -> None:
    q.status = QuestionStatus.ASKED
    q.authority = "owner"
    q.asked_at = now
    q.nudges_sent = 0
    q.last_nudged_at = None
    q.decide_at = None
    q.escalation_reason = reason
    q.recommendation = reason


def apply_pr_rulings(
    *,
    tenant_id: str | None,
    records: list[EngineerRunRecord],
    manifests_by_name: dict[str, Manifest],
    questions_store: QuestionStoreLike,
    engineer_runs_store: Any,
    open_github: Callable[[Manifest], GitHubClient | None],
    now: datetime | None = None,
    dry_run: bool = False,
) -> list[RulingOutcome]:
    """Carry out the answer to each escalated open PR's question."""
    from minions.crews.skip_reasons import close_episode

    now = now or datetime.now(tz=UTC)
    outcomes: list[RulingOutcome] = []
    for record in records:
        qid = record.escalated_question_id
        if qid is None or (tenant_id is not None and record.tenant_id != tenant_id):
            continue
        if record.pr_number is None or record.pr_state not in (None, "open"):
            continue
        if record.ruling_applied_question_id == qid:
            continue  # carried out already; "leave" stays left

        def out(
            status: RulingStatus,
            reason: str,
            *,
            _r: EngineerRunRecord = record,
            _q: str = qid,
            **kw: Any,
        ) -> RulingOutcome:
            o = RulingOutcome(
                decision_id=_r.decision_id,
                project=_r.project,
                pr_number=_r.pr_number,
                question_id=_q,
                status=status,
                reason=reason,
                **kw,
            )
            outcomes.append(o)
            return o

        try:
            q = questions_store.get(qid)
            if q is None:
                out("waiting", "escalation question not found")
                continue
            if _defers_to_po(q):
                # The owner picked the default, which says the Product Owner
                # decides. Hand it to the PO's judgment now instead of asking
                # the owner again (Dec 26: twin #120/#121 sat re-asked).
                if not dry_run:
                    q.status = QuestionStatus.ASKED
                    q.authority = "po"
                    q.decide_at = now
                    q.judgment_queued_at = None
                    q.escalation_reason = "You left this to the Product Owner."
                    q.recommendation = None
                    questions_store.save(q)
                out("waiting", "the owner left it to the Product Owner", by="owner")
                continue
            action, by = ruling_of(q)
            if not by:
                out("waiting", f"escalation is {q.status.value}")
                continue
            if action is None:
                if by == "owner":
                    if not dry_run:
                        _reask(q, reason=_UNCLEAR, now=now)
                        questions_store.save(q)
                    out("reasked", "the owner's answer named no action", by=by)
                else:
                    # A crew decision with no action is the old prose ruling:
                    # put it to the owner instead of letting it sit.
                    if not dry_run:
                        _reask(q, reason=_CREW_LIMIT if record.rounds_granted_by_crew else
                               "The crew's decision didn't say what to do with the PR. "
                               "Another round, close it, or leave it for you?", now=now)  # fmt: skip
                        questions_store.save(q)
                    out("reasked", "the crew's decision named no action", by=by)
                continue
            if (
                action == "another_round"
                and by == "crew"
                and record.rounds_granted_by_crew >= CREW_ROUNDS_PER_PR
            ):
                if not dry_run:
                    _reask(q, reason=_CREW_LIMIT, now=now)
                    questions_store.save(q)
                out("reasked", "the crew already granted its extra round", by=by)
                continue

            manifest = manifests_by_name.get(record.project)
            moved = _head_moved(record, manifest, open_github)
            if moved is not None and action != "leave":
                # The ruling was made about another version of the PR, for
                # example the owner pushed a fix since. Ask again about this one.
                if not dry_run:
                    _reask(q, reason=_MOVED.format(head=moved[:7]), now=now)
                    questions_store.save(q)
                out("reasked", f"the PR moved to {moved[:7]} since the escalation", by=by)
                continue
            if dry_run:
                out("applied", "dry run", action=action, by=by)
                continue

            if action == "close":
                github = open_github(manifest) if manifest is not None else None
                if github is None:
                    out("error", "no GitHub access to close the PR", action=action, by=by)
                    continue
                with github:
                    github.comment_on_pull_request(
                        number=record.pr_number,
                        body=(
                            "🧹 **Closing this pull request**\n\n"
                            f"Decided on the escalation ({'owner' if by == 'owner' else 'crew'}): "
                            "the repair attempts didn't converge, so the work goes back "
                            "to planning."
                        ),
                    )
                    github.close_pull_request(number=record.pr_number)
                record.pr_state = "closed"
            elif action == "another_round":
                record.followup_attempts = 0
                record.review_round = 0
                record.escalated_question_id = None
                record.escalated_at_head = None
                record.repair_lease_holder = None
                close_episode(record)
                if by == "crew":
                    record.rounds_granted_by_crew += 1
                elif q.answer and normalize_pr_action(q.answer) is None:
                    # The owner's own words go into the repair's plan.
                    record.owner_feedback = q.answer
                github = open_github(manifest) if manifest is not None else None
                if github is not None:
                    with suppress(Exception), github:
                        github.comment_on_pull_request(
                            number=record.pr_number,
                            body=(
                                "🔁 **Another repair round**\n\n"
                                "Decided on the escalation: the repair counters are reset "
                                "and the crew picks this pull request up again."
                            ),
                        )
            record.ruling_applied_question_id = str(qid)
            record.ruling_applied_action = action
            record.ruling_applied_at = now
            engineer_runs_store.update(record)
            out("applied", f"{action} ({by})", action=action, by=by)
        except Exception as e:  # noqa: BLE001 - one PR never stops the sweep
            logger.warning("ruling for %s failed: %s", record.pr_url, e)
            out("error", f"{type(e).__name__}: {e}"[:300])
    return outcomes


__all__ = [
    "CREW_ROUNDS_PER_PR",
    "PR_ACTIONS",
    "PrAction",
    "RulingOutcome",
    "apply_pr_rulings",
    "normalize_pr_action",
    "parse_owner_answer",
    "parse_pr_action",
    "ruling_of",
]
