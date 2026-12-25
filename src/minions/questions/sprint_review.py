"""The sprint_review owner ask at sprint close (delivery-floor D5).

When a sprint closes, the floor sweep (``sprint_audit/floor.py``) files
exactly one Question Record of kind ``sprint_review`` for the sprint,
related to the sprint's decision. Its ``filed_snapshot`` lists the
shipped orders — merged orders, plus crew-ready-but-unmerged orders
when the floor basis for the sprint is ``crew_ready`` — as
``{"orders": [{task_id, title, pr_number, pr_url}, ...]}`` (a replan
replacement also carries ``partial: True``, from its task's
``replan_partial`` payload marker, and its line in the ask is marked
"(partial)"), so the answer binds to exactly those orders. The question text is the compact
ask: per shipped order a thumbs up/down request, plus one
"look into next: …" line. Delivery, reminders and HQ display are the
question machinery's, unchanged.

Like ``merge_pr`` and ``floor_waiver``, the kind is never PO-judged and
never deadline-defaulted (see ``questions/sweep.py``): a defaulted
thumbs-up would be the crew grading itself.

The owner's answer is parsed ONCE, where the answer is recorded
(``questions/service.py:answer_question``), into the pinned shape task
7's learning supersede reads::

    approval_revision = {"thumbs": {"<task_id>": "up" | "down"},
                         "look_into": "<text>"}

Parsing never raises on an owner answer: an order the owner doesn't
mention gets no thumbs entry (never an invented one), and an answer
with no parseable thumbs still stores the shape with empty thumbs and
the raw text as the look-into.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from minions.models.question import QuestionRecord
from minions.questions.ask import ask, blocks_decision

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.task import Task
    from minions.sprint_audit.floor import FloorResult

SPRINT_REVIEW = "sprint_review"

LOOK_INTO_MARKER = "look into next:"


def shipped_orders(result: FloorResult, tasks: Sequence[Task]) -> list[dict[str, Any]]:
    """The snapshot entries for a closed sprint's shipped orders.

    Merged orders always ship. Crew-ready-but-unmerged orders ship
    only when the floor basis is ``crew_ready`` — under a ``merged``
    basis they have not shipped by the sprint's own measure. Order
    follows the floor result's PR order; a PR whose task is unknown
    contributes nothing (no title to bind the answer to)."""
    by_pr: dict[int, Task] = {}
    for t in tasks:
        if t.pr_number is not None:
            by_pr.setdefault(t.pr_number, t)
    numbers: list[int] = list(result.merged_prs)
    if result.basis == "crew_ready":
        numbers += [n for n in result.ready_prs if n not in result.merged_prs]
    orders: list[dict[str, Any]] = []
    for n in numbers:
        task = by_pr.get(n)
        if task is None:
            continue
        entry: dict[str, Any] = {
            "task_id": str(task.id),
            "title": task.title,
            "pr_number": n,
            "pr_url": task.pr_url,
        }
        # A replan replacement delivers only part of its original order;
        # its task carries the marker the replan stamps at creation, and
        # the listing carries it through so the owner reviews it as
        # partial, not as the full original promise.
        if task.payload.get("replan_partial"):
            entry["partial"] = True
        orders.append(entry)
    return orders


def review_question(
    orders: Sequence[dict[str, Any]],
    *,
    decision: Decision,
    now: datetime | None = None,
) -> QuestionRecord:
    """The one sprint_review ask for a closed sprint (D5).

    Modelled on ``merge_ask`` / the floor waiver: kind
    ``sprint_review``, the owner's alone — the sweep excludes it from
    PO judgment and deadline defaults exactly where ``merge_pr`` is
    excluded. ``filed_snapshot`` carries the shipped orders (the
    submit-time snapshot shape from ``questions/view.py`` is not used
    here: the floor sweep saves the record directly, as it does the
    waiver, and the snapshot IS the shipped list)."""
    lines = [f"Sprint {decision.sprint_number} shipped {len(orders)} order(s). Your take?"]
    for o in orders:
        ref = f"PR #{o['pr_number']}" if o.get("pr_number") is not None else "no PR"
        partial = " (partial)" if o.get("partial") else ""
        lines.append(f"- {o['title']} ({ref}){partial}: 👍 or 👎?")
    lines.append("Look into next: …")
    q = ask(
        project=decision.project,
        asker_role="crew",
        asker_agent_id=f"crew@{decision.project}",
        question="\n".join(lines),
        why=(
            "Your thumbs and look-into steer the next plan: a thumbs-down "
            "on shipped work becomes a repair the next plan must answer, "
            "and the crew cannot grade its own sprint."
        ),
        default="No thumbs recorded; the next plan proceeds without your steer.",
        blocks=blocks_decision(decision.id),
        related_decision_id=decision.id,
        authority="owner",
        created_at=now or datetime.now(tz=UTC),
        kind=SPRINT_REVIEW,
    )
    q.filed_snapshot = {"orders": [dict(o) for o in orders]}
    return q


def already_filed(questions: Iterable[QuestionRecord], decision_id: object) -> bool:
    """A sprint_review already exists for this sprint's decision —
    one per sprint, ever, whatever its status."""
    return any(
        q.kind == SPRINT_REVIEW and str(q.related_decision_id) == str(decision_id)
        for q in questions
    )


# --- answer parsing -----------------------------------------------------------

_UP_WORDS = ("👍", "thumbs up", "thumbs-up", "up", "yes", "liked", "like", "good", "+1")
_DOWN_WORDS = ("👎", "thumbs down", "thumbs-down", "down", "no", "disliked", "dislike", "bad", "-1")


def _word_re(words: tuple[str, ...]) -> re.Pattern[str]:
    # Alphabetic words need boundaries ("no" must not match inside
    # "noted", "up" not inside "setup"); symbols/emoji match literally.
    parts = [
        rf"\b{re.escape(w)}\b" if w[0].isalpha() else re.escape(w)
        for w in sorted(words, key=len, reverse=True)
    ]
    return re.compile("|".join(parts), re.IGNORECASE)


_UP_RE = _word_re(_UP_WORDS)
_DOWN_RE = _word_re(_DOWN_WORDS)
_MARKER_RE = re.compile(r"look\s+into\s+next\s*:", re.IGNORECASE)


def _thumb_in(segment: str) -> str | None:
    """The thumbs verdict in one answer segment, or None.

    Both directions present is ambiguous — no entry, never a guess."""
    up = _UP_RE.search(segment) is not None
    down = _DOWN_RE.search(segment) is not None
    if up == down:
        return None
    return "up" if up else "down"


def _mention_start(segment: str, order: dict[str, Any]) -> int | None:
    """Where a segment names this order, or None: by task id, by title,
    by PR reference (``#7`` / ``PR 7`` / ``PR #7`` — a bare number alone
    is too weak, counts in prose must not bind an order), or by PR URL."""
    low = segment.lower()
    starts: list[int] = []
    task_id = str(order.get("task_id") or "").lower()
    if task_id and task_id in low:
        starts.append(low.index(task_id))
    title = str(order.get("title") or "").strip().lower()
    if title and title in low:
        starts.append(low.index(title))
    number = order.get("pr_number")
    if number is not None:
        m = re.search(rf"pr\s*#?\s*{number}\b|#{number}\b", low)
        if m is not None:
            starts.append(m.start())
    url = str(order.get("pr_url") or "").lower()
    if url and url in low:
        starts.append(low.index(url))
    return min(starts) if starts else None


def parse_sprint_review_answer(
    answer: str | None, orders: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """Parse an owner's sprint_review answer into the pinned shape.

    Returns ``{"thumbs": {task_id: "up"|"down"}, "look_into": str}``.
    The answer is split into segments (lines, then sentence-ish
    chunks); a segment that names an order and carries exactly one
    thumbs direction gives that order its entry. The look-into text
    is what follows a "look into next:" marker (to the end of the
    answer); with no marker, it is the answer's remaining free text —
    the segments that named no order — or "" when there is none.
    Never raises."""
    text = (answer or "").strip()
    parsed: dict[str, Any] = {"thumbs": {}, "look_into": ""}
    if not text:
        return parsed
    try:
        look_into: str | None = None
        body = text
        m = _MARKER_RE.search(text)
        if m is not None:
            look_into = text[m.end() :].strip()
            body = text[: m.start()].strip()
        thumbs: dict[str, str] = {}
        free: list[str] = []
        segments = [s.strip() for s in re.split(r"[\n;]+", body) if s.strip()]
        for segment in segments:
            named = [
                (start, o) for o in orders if (start := _mention_start(segment, o)) is not None
            ]
            if not named:
                free.append(segment)
                continue
            if len(named) == 1:
                thumb = _thumb_in(segment)
                if thumb is not None:
                    thumbs.setdefault(str(named[0][1]["task_id"]), thumb)
                continue
            # Several orders in one segment ("PR #7 👍, PR #8 👎"):
            # each order's verdict is the text from its mention to the
            # next order's mention.
            named.sort(key=lambda p: p[0])
            for i, (start, o) in enumerate(named):
                end = named[i + 1][0] if i + 1 < len(named) else len(segment)
                thumb = _thumb_in(segment[start:end])
                if thumb is not None:
                    thumbs.setdefault(str(o["task_id"]), thumb)
        parsed["thumbs"] = thumbs
        if look_into is not None:
            parsed["look_into"] = look_into
        elif free:
            parsed["look_into"] = " ".join(free).strip()
        if not thumbs and look_into is None:
            # Nothing parsed at all: keep the raw text as the look-into
            # rather than dropping the owner's words.
            parsed["look_into"] = text
        return parsed
    except Exception:  # noqa: BLE001 - an owner answer must never fail to record
        return {"thumbs": {}, "look_into": text}
