"""Orders from the immutable approved plan (throughput-value T-2, #751).

Dot's gate on #773 (item 5): order identity is frozen from the **approved
structured plan** itself, not from the mutable tasks that execution creates
later (refinement mints random task ids at execute time). This module turns
one approved plan into its orders deterministically:

- the approved source is the plan's canonical JSON and its SHA-256, kept
  whole so what was approved can always be shown exactly;
- each order's id is a UUIDv5 of the decision and the order's position in
  that plan (``feature/0``, or ``feature/0/1`` for an expanded subtask),
  so the same approved plan always gives the same order ids;
- each order's content comes from ``refinement.task_fields_for_item``, the
  one function refinement also uses, so the revision frozen here is the
  revision of the task refinement saves for the same item.

Nothing here reads or writes a store, and nothing calls it yet: it is dark
until the claim step binds execution to these identities. A plan with no
orders is refused (no invented identity for a taskless or legacy plan).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, field_validator

from minions.crews.refinement import plan_entries, task_fields_for_item
from minions.models.sprint_plan import StructuredSprintPlan
from minions.models.task import Task
from minions.orders.identity import CONTENT_VERSION, FrozenPlan, freeze
from minions.stage_receipts.model import canonical_id

#: Fixed namespace for order ids, uuid5(NAMESPACE_URL, "minions/orders/v1").
#: Never change it: every frozen order id is derived from it.
ORDER_NAMESPACE = UUID("8521a59b-6425-5e38-88c7-2a9ae204a589")
#: Bumped if the id derivation ever changes, so old and new ids never collide.
ORDER_ID_VERSION = 1
SOURCE_VERSION = 1

_REPO = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?/[a-z0-9._-]+$")


def _sha256(value: object) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


class ApprovalScope(BaseModel):
    """Where an approval applies: canonical ids only, never display names."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project_id: str
    generation: int
    repo: str
    decision_id: str

    @field_validator("tenant_id", "project_id", mode="before")
    @classmethod
    def _uuid(cls, v: object) -> str:
        if not isinstance(v, (str, UUID)):
            raise ValueError("expected a UUID")
        return str(UUID(str(v).strip()))

    @field_validator("decision_id", mode="before")
    @classmethod
    def _decision(cls, v: object) -> str:
        # A sprint decision's id is a UUID; nothing else is approvable here.
        if not isinstance(v, (str, UUID)):
            raise ValueError("expected a decision UUID")
        return str(UUID(str(v).strip()))

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, v: object) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ValueError("generation is a positive integer")
        return v

    @field_validator("repo", mode="before")
    @classmethod
    def _repo(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("expected owner/repo")
        out = v.strip().lower().removesuffix(".git")
        if not _REPO.fullmatch(out):
            raise ValueError(f"not an owner/repo: {v!r}")
        return out


def source_envelope(plan_data: dict[str, Any], war_room_id: str | None) -> dict[str, Any]:
    """Everything materialization reads, as recorded: the approved plan, the
    war room id that becomes part of a war-room order's content, and the
    versions of every derivation (Dot #786 item 1)."""
    return {
        "v": SOURCE_VERSION,
        "order_id_v": ORDER_ID_VERSION,
        "content_v": CONTENT_VERSION,
        "war_room_id": war_room_id,
        "plan": plan_data,
    }


def source_revision_of(envelope: dict[str, Any]) -> str:
    """The SHA-256 revision of a recorded source envelope."""
    return _sha256(envelope)


def sha256_of(value: object) -> str:
    """SHA-256 of a value's canonical JSON."""
    return _sha256(value)


def approved_source(
    plan: StructuredSprintPlan, war_room_id: str | None = None
) -> tuple[dict[str, Any], str]:
    """The approved source envelope as canonical data, and its revision."""
    envelope = source_envelope(plan.model_dump(mode="json"), war_room_id)
    return envelope, source_revision_of(envelope)


def order_id_for(decision_id: str, path: str) -> str:
    """The order's id: deterministic from the decision and plan position."""
    if not path or path != path.strip():
        raise ValueError("an order needs its plan position")
    name = f"order/v{ORDER_ID_VERSION}/{canonical_id(decision_id)}/{path}"
    return str(uuid5(ORDER_NAMESPACE, name))


@dataclass(frozen=True)
class MaterializedPlan:
    """One approved plan as frozen orders, with where each came from.

    Only ``materialize`` makes one. A store never accepts one from a caller:
    it re-materializes from the recorded source (Dot #786 item 1)."""

    source_revision: str
    frozen: FrozenPlan
    #: order id -> plan position
    paths: dict[str, str]


def materialize(
    plan: StructuredSprintPlan,
    *,
    scope: ApprovalScope,
    project: str,
    sprint_number: int | None = None,
    war_room_id: str | None = None,
) -> MaterializedPlan:
    """Every order of one approved plan, frozen from the plan itself.

    ``war_room_id`` is the decision's own at approval: it is part of a war
    room order's approved content (``identity.APPROVED_SCHEDULE_KEYS``)."""
    _envelope, source_revision = approved_source(plan, war_room_id)
    tasks: list[Task] = []
    paths: dict[str, str] = {}
    for entry in plan_entries(plan, decision_id=scope.decision_id):
        parent = entry.parent
        title, description, acceptance, payload = task_fields_for_item(
            parent_title=parent.title if parent else None,
            item=entry.item,
            parent_priority=parent.war_room_priority if parent else None,
            parent_wave=parent.wave if parent else None,
            parent_kpi=parent.kpi if parent else None,
            war_room_id=war_room_id,
        )
        order_id = order_id_for(scope.decision_id, entry.path)
        if order_id in paths:
            raise ValueError(f"plan position {entry.path} appears twice")
        paths[order_id] = entry.path
        tasks.append(
            Task(
                id=UUID(order_id),
                decision_id=UUID(scope.decision_id),
                project=project,
                sprint_number=sprint_number,
                category=entry.category,
                title=title,
                description=description,
                acceptance_criteria=acceptance,
                owner_role="unassigned",  # bookkeeping: never part of the revision
                payload=payload,
            )
        )
    frozen = freeze(
        tasks,
        tenant_id=scope.tenant_id,
        project_id=scope.project_id,
        generation=scope.generation,
        repo=scope.repo,
        decision_id=scope.decision_id,
    )
    return MaterializedPlan(source_revision=source_revision, frozen=frozen, paths=paths)


def rematerialize(envelope: dict[str, Any], scope: ApprovalScope) -> MaterializedPlan:
    """Materialize again from a recorded source envelope. A source recorded
    under other derivation versions is refused, never reinterpreted."""
    if (
        envelope.get("v") != SOURCE_VERSION
        or envelope.get("order_id_v") != ORDER_ID_VERSION
        or envelope.get("content_v") != CONTENT_VERSION
    ):
        raise ValueError("a source recorded under other derivation versions")
    plan = StructuredSprintPlan.model_validate(envelope["plan"])
    if plan.model_dump(mode="json") != envelope["plan"]:
        raise ValueError("the recorded plan is not in canonical form")
    war_room_id = envelope.get("war_room_id")
    if war_room_id is not None and not isinstance(war_room_id, str):
        raise ValueError("war_room_id must be text")
    # The display name and sprint number are bookkeeping, never content.
    return materialize(plan, scope=scope, project="-", war_room_id=war_room_id)
