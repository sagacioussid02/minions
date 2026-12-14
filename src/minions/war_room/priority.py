"""War-room priority labels (openspec war-room-mode D2, D3).

While a war room is live on a project, every item the planning crew
proposes is labelled by its relation to the declared outcome: P0 delivers
it, P1 unblocks a P0, P2 is everything else. The label is stamped when the
work is created and never inferred later, so work planned outside a war
room stays unlabelled.

The crew picks the labels; this module checks them deterministically, so a
P0 can't be handed out freely: a P0 item must mention what the outcome is
about (``outcome_terms``), or it is demoted to P2.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterator
from datetime import datetime
from typing import Literal

from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.war_room.models import WarRoom
from minions.war_room.store import WarRoomStoreLike

logger = logging.getLogger(__name__)

WarRoomPriority = Literal["p0", "p1", "p2"]
PRIORITIES: tuple[WarRoomPriority, ...] = ("p0", "p1", "p2")

# GitHub label per priority: (name, colour, description).
GITHUB_LABELS: dict[WarRoomPriority, tuple[str, str, str]] = {
    "p0": ("minions:war-room-p0", "b60205", "War room: delivers the declared outcome"),
    "p1": ("minions:war-room-p1", "d93f0b", "War room: unblocks a P0 item"),
    "p2": ("minions:war-room-p2", "c5def5", "War room: not on the outcome's path"),
}

_STOPWORDS = frozenset(
    [
        "about",
        "after",
        "again",
        "against",
        "also",
        "because",
        "been",
        "before",
        "being",
        "between",
        "both",
        "could",
        "does",
        "doing",
        "done",
        "during",
        "each",
        "from",
        "further",
        "have",
        "having",
        "here",
        "into",
        "just",
        "more",
        "most",
        "must",
        "only",
        "other",
        "over",
        "same",
        "should",
        "some",
        "such",
        "than",
        "that",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "under",
        "until",
        "very",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "within",
        "without",
        "would",
        "your",
        "make",
        "makes",
        "made",
        "work",
        "works",
        "working",
        "fix",
        "fixed",
        "fixes",
        "ensure",
        "sure",
        "every",
    ]
)


def outcome_terms(outcome: str) -> set[str]:
    """The words that say what the outcome is about (4+ letters, no filler)."""
    words = re.findall(r"[a-z0-9]+", outcome.lower())
    return {w for w in words if len(w) >= 4 and w not in _STOPWORDS}


def _mentions_outcome(item: PlanItem, terms: set[str]) -> bool:
    if not terms:
        return True  # nothing to check against: trust the crew
    text = f"{item.title} {item.rationale} {item.acceptance_criteria}".lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    # A light stem match: "checkout" matches "checkouts", "payment" matches
    # "payments", without pulling in a stemmer.
    return any(
        w == t or w.startswith(t) or (len(w) >= 4 and t.startswith(w)) for t in terms for w in words
    )


def _items(plan: StructuredSprintPlan) -> Iterator[PlanItem]:
    for section in (plan.features, plan.bugs, plan.tech_debt, plan.ops, plan.docs):
        yield from section


def brief_block(room: WarRoom) -> str:
    """What the planning crew is told while a war room is live (D3)."""
    return (
        "WAR ROOM IS LIVE on this project. The owner declared one outcome as the top "
        f"priority until {room.ends_at:%Y-%m-%d %H:%M} UTC: {room.outcome!r}. Plan "
        "toward it. Label EVERY item (and every subtask) with a `war_room_priority` "
        'field: "p0" if the item delivers that outcome, "p1" if it unblocks a p0 '
        'item, "p2" otherwise. Have at least one p0 item. A p0 item must say, in its '
        "title, rationale or acceptance criteria, what part of the outcome it "
        "delivers; p0 items that don't are demoted to p2. On every p0 and p1 item, "
        "list the repo paths it will change in a `files` field: items that share no "
        "files run in parallel. p2 items go to the parking lot and run only after "
        "the war room ends, so file only what moves the outcome; put drive-by "
        "findings in p2."
    )


def label_violations(plan: StructuredSprintPlan, room: WarRoom) -> list[str]:
    """Problems the crew gets one retry to fix (same loop as composition)."""
    terms = outcome_terms(room.outcome)
    problems: list[str] = []
    items = list(_items(plan))
    unlabelled = [i.title for i in items if i.war_room_priority is None]
    if unlabelled:
        problems.append(
            "war room: every item needs war_room_priority p0/p1/p2; missing on: "
            + "; ".join(unlabelled[:5])
        )
    p0 = [i for i in items if i.war_room_priority == "p0"]
    if items and not p0:
        problems.append(f"war room: no p0 item delivers the outcome {room.outcome!r}")
    off_topic = [i.title for i in p0 if not _mentions_outcome(i, terms)]
    if off_topic:
        problems.append(
            f"war room: p0 items must say what part of {room.outcome!r} they deliver: "
            + "; ".join(off_topic[:5])
        )
    return problems


def _enforce_item(item: PlanItem, terms: set[str], inherited: WarRoomPriority | None) -> list[str]:
    notes: list[str] = []
    if item.war_room_priority is None:
        item.war_room_priority = inherited or "p2"
    if item.war_room_priority == "p0" and not _mentions_outcome(item, terms):
        item.war_room_priority = "p2"
        notes.append(f"demoted to p2 (doesn't mention the outcome): {item.title}")
    for sub in item.subtasks:
        notes.extend(_enforce_item(sub, terms, item.war_room_priority))
    return notes


def enforce_labels(
    plan: StructuredSprintPlan, room: WarRoom
) -> tuple[StructuredSprintPlan, list[str]]:
    """Final, deterministic pass: no item leaves unlabelled, no free P0s.

    Unlabelled items become P2 (subtasks inherit their parent's label);
    a P0 that doesn't mention the outcome becomes P2. Returns a copy and a
    note per demotion.
    """
    out = plan.model_copy(deep=True)
    terms = outcome_terms(room.outcome)
    notes: list[str] = []
    for item in _items(out):
        notes.extend(_enforce_item(item, terms, None))
    return out, notes


def highest(plan: StructuredSprintPlan) -> WarRoomPriority | None:
    """The most urgent label in the plan, for the Decision as a whole."""
    found = {i.war_room_priority for i in _items(plan)}
    return next((p for p in PRIORITIES if p in found), None)


def tenant_for(manifest_tenant_id: str | None) -> str | None:
    """The tenant a project's war room belongs to: its own, else the founder's."""
    return manifest_tenant_id or os.environ.get("MINIONS_FOUNDER_TENANT_ID") or None


def live_room_for(
    project: str,
    tenant_id: str | None,
    *,
    store: WarRoomStoreLike | None = None,
    now: datetime | None = None,
) -> WarRoom | None:
    """The war room live on ``project``, or None.

    Never raises: planning goes ahead unlabelled if the war room can't be
    read (for example before migration 0038 is applied).
    """
    tenant = tenant_for(tenant_id)
    if tenant is None:
        return None
    try:
        if store is None:
            from minions.war_room.store_factory import make_war_room_store

            store = make_war_room_store()
        room = store.live(tenant, now)
    except Exception:  # noqa: BLE001 - a war room never blocks planning
        logger.warning("war room: could not read the live war room", exc_info=True)
        return None
    if room is None or room.project != project:
        return None
    return room
