"""Frozen order identity (throughput-value T-2, #751)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from minions.models.task import Task
from minions.orders.identity import (
    FrozenPlan,
    OrderIdentity,
    approved_revision,
    drift,
    freeze,
    order_content,
    order_revision,
)
from minions.stage_receipts.model import StageReceipt

TENANT = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
PROJECT = "59e955fb-353b-4169-809f-591698462ed3"
DECISION = UUID("3b1f8f3e-5d55-4a0f-9a3c-4d3c1b6e2a10")


def _task(**kw: object) -> Task:
    base: dict[str, object] = {
        "id": uuid4(),
        "decision_id": DECISION,
        "project": "go-tally",
        "category": "feature",
        "title": "Add FormatMoney helper with tests",
        "description": "Format cents as a money string.",
        "acceptance_criteria": "FormatMoney(1234) == '$12.34'",
        "owner_role": "engineer",
        "payload": {"files": ["money.go", "money_test.go"], "work_order": {"checks": ["go test"]}},
    }
    base.update(kw)
    return Task.model_validate(base)


def _freeze(tasks: list[Task]) -> FrozenPlan:
    return freeze(
        tasks, tenant_id=TENANT, project_id=PROJECT, generation=1, repo="minionsy/go-tally",
        decision_id=str(DECISION),
    )  # fmt: skip


def test_same_content_same_revision() -> None:
    a = _task()
    b = a.model_copy(update={"status": "done", "pr_number": 7, "owner_display_name": "Sasha"})
    assert order_revision(a) == order_revision(b)


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Document money formatting"},
        {"description": "Something else"},
        {"acceptance_criteria": ""},
        {"category": "docs"},
        {"payload": {"files": ["README.md"], "work_order": {"checks": ["go test"]}}},
        {"payload": {"files": ["money.go", "money_test.go"]}},
    ],
)
def test_any_promised_change_is_a_new_revision(change: dict[str, object]) -> None:
    a = _task()
    assert order_revision(a) != order_revision(a.model_copy(update=change))


def test_bookkeeping_is_not_content() -> None:
    a = _task()
    noisy = dict(a.payload) | {
        "blocked_reason": "x", "blocked_since": "2026-12-29", "replanned_by": "y",
        "replan_attempt": 2, "replan_of": "z", "replan_partial": True,
    }  # fmt: skip
    b = a.model_copy(update={"payload": noisy, "estimated_effort": "xl", "owner_role": "qa"})
    assert order_revision(a) == order_revision(b)


def test_text_spelling_is_normalised_but_wording_is_kept() -> None:
    a = _task(description="Line one.\nLine two.")
    assert order_revision(a) == order_revision(
        a.model_copy(update={"description": "  Line one.\r\nLine two.\n"})
    )
    assert order_revision(a) != order_revision(
        a.model_copy(update={"description": "Line one. Line two."})
    )


def test_content_names_its_version() -> None:
    assert order_content(_task())["v"] == 1


def test_go_tally_retitle_is_revised_not_same() -> None:
    """go-tally #3: FormatMoney quietly became a docs change."""
    t = _task()
    plan = _freeze([t])
    retitled = t.model_copy(
        update={"title": "Document money formatting", "category": "docs", "payload": {}}
    )
    assert drift(plan, [retitled]) == {str(t.id): "revised"}
    assert drift(plan, [t]) == {str(t.id): "same"}


def test_drift_added_and_removed() -> None:
    a, b = _task(), _task(title="Second")
    plan = _freeze([a, b])
    c = _task(title="New")
    assert drift(plan, [a, c]) == {
        str(a.id): "same", str(c.id): "added", str(b.id): "removed",
    }  # fmt: skip


def test_freeze_is_order_independent_and_deterministic() -> None:
    a, b = _task(), _task(title="Second")
    p1, p2 = _freeze([a, b]), _freeze([b, a])
    assert p1 == p2
    assert len(p1.orders) == 2


def test_plan_revision_changes_with_any_order() -> None:
    a, b = _task(), _task(title="Second")
    p1 = _freeze([a, b])
    p2 = _freeze([a, b.model_copy(update={"title": "Second, changed"})])
    assert p1.approved_revision != p2.approved_revision
    ia, ja = p1.by_order()[str(a.id)], p2.by_order()[str(a.id)]
    assert ia != ja and ia.digest != ja.digest
    # The unchanged order is still the same order across the re-approval.
    assert ia.same_order(ja)
    ib, jb = p1.by_order()[str(b.id)], p2.by_order()[str(b.id)]
    assert not ib.same_order(jb)


def test_freeze_refuses_another_decisions_task() -> None:
    with pytest.raises(ValueError, match="another decision"):
        _freeze([_task(), _task(decision_id=uuid4())])


def test_freeze_refuses_duplicate_order() -> None:
    a = _task()
    with pytest.raises(ValueError, match="twice"):
        _freeze([a, a])


def test_identity_requires_every_part() -> None:
    plan = _freeze([_task()])
    ident = plan.orders[0]
    for field in OrderIdentity.model_fields:
        data = ident.model_dump()
        data.pop(field)
        with pytest.raises(ValidationError):
            OrderIdentity.model_validate(data)


def test_identity_one_spelling() -> None:
    plan = _freeze([_task()])
    ident = plan.orders[0]
    data = ident.model_dump() | {
        "tenant_id": TENANT.upper(),
        "project_id": "{" + PROJECT + "}",
        "repo": " MinionsY/Go-Tally.git ",
        "decision_id": str(DECISION).upper(),
    }
    same = OrderIdentity.model_validate(data)
    assert same == ident and same.digest == ident.digest


@pytest.mark.parametrize(
    "bad",
    [
        {"tenant_id": "not-a-uuid"},
        {"project_id": "go-tally"},
        {"repo": "go-tally"},
        {"generation": 0},
        {"order_revision": "has space"},
        {"order_revision": "unknown"},
        {"approved_revision": "unknown"},
        {"approved_revision": "A" * 64},
        {"generation": True},
        {"generation": "1"},
    ],
)
def test_identity_rejects_bad_parts(bad: dict[str, object]) -> None:
    plan = _freeze([_task()])
    data = plan.orders[0].model_dump() | bad
    with pytest.raises(ValidationError):
        OrderIdentity.model_validate(data)


def test_generation_and_repo_are_part_of_identity() -> None:
    ident = _freeze([_task()]).orders[0]
    assert not ident.same_order(ident.model_copy(update={"generation": 2}))
    assert not ident.same_order(ident.model_copy(update={"repo": "other/go-tally"}))
    assert not ident.same_order(ident.model_copy(update={"tenant_id": str(uuid4())}))


def test_approved_revision_ignores_id_spelling() -> None:
    oid = str(uuid4())
    assert approved_revision(str(DECISION), {oid: "a" * 64}) == approved_revision(
        str(DECISION).upper(), {oid.upper(): "a" * 64}
    )


def test_identity_fits_a_stage_receipt() -> None:
    """The frozen identity is exactly the scope a T-1b receipt needs."""
    from datetime import UTC, datetime

    ident = _freeze([_task()]).orders[0]
    now = datetime(2026, 12, 29, tzinfo=UTC)
    r = StageReceipt(
        **ident.model_dump(), project="go-tally", kind="approved", status="approved",
        source="approval", source_time=now, observed_at=now,
        reference=f"decision:{ident.decision_id}",
    )  # fmt: skip
    assert r.order_revision == ident.order_revision
    assert r.approved_revision == ident.approved_revision


@pytest.mark.parametrize(
    "change",
    [{"wave": 1}, {"war_room_priority": "p0"}, {"war_room_id": "wr-2"}],
)
def test_the_approved_schedule_is_part_of_the_revision(change: dict[str, object]) -> None:
    """Dot #773 item 2: moving an order from wave 2 to wave 1 admits it
    early, so it is not the order that was approved."""
    a = _task(payload={"files": ["money.go"], "wave": 2, "war_room_priority": "p1"})
    b = a.model_copy(update={"payload": dict(a.payload) | change})
    assert order_revision(a) != order_revision(b)


def test_drift_refuses_another_decisions_task() -> None:
    """Dot #773 item 1: same id and content from another decision is not same."""
    t = _task()
    plan = _freeze([t])
    with pytest.raises(ValueError, match="another decision"):
        drift(plan, [t.model_copy(update={"decision_id": uuid4()})])


def test_drift_refuses_duplicate_rows() -> None:
    """Dot #773 item 1: [revised, original] must not overwrite to same."""
    t = _task()
    plan = _freeze([t])
    with pytest.raises(ValueError, match="twice"):
        drift(plan, [t.model_copy(update={"title": "Changed"}), t])


def test_a_digest_with_a_trailing_newline_is_refused() -> None:
    """Dot #773 round 2 item 1: one spelling for one revision."""
    ident = _freeze([_task()]).orders[0]
    for field in ("order_revision", "approved_revision"):
        data = ident.model_dump() | {field: getattr(ident, field) + "\n"}
        with pytest.raises(ValidationError):
            OrderIdentity.model_validate(data)
    data = ident.model_dump() | {"repo": "minionsy/go-tally\n"}
    assert OrderIdentity.model_validate(data).repo == "minionsy/go-tally"  # stripped, not kept


def test_an_empty_plan_has_no_identity() -> None:
    """Dot #773 round 2 item 2: no invented revision for a taskless plan."""
    with pytest.raises(ValueError, match="no order"):
        _freeze([])
    with pytest.raises(ValueError, match="no order"):
        drift(FrozenPlan(approved_revision="a" * 64, orders=()), [_task()])


@pytest.mark.parametrize(
    "revisions",
    [
        {str(uuid4()): "unknown"},
        {str(uuid4()): "a" * 64 + "\n"},
        {},
    ],
)
def test_approved_revision_refuses_bad_input(revisions: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        approved_revision(str(DECISION), revisions)


def test_approved_revision_refuses_one_order_in_two_spellings() -> None:
    oid = str(uuid4())
    with pytest.raises(ValueError, match="twice"):
        approved_revision(str(DECISION), {oid: "a" * 64, oid.upper(): "b" * 64})
