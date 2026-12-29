"""T-2 step 2 (#751): orders frozen from the approved plan, lineage and the
approved plan store with its authorization epoch. Dark: nothing calls these
yet. Native Postgres coverage is in test_order_approvals_postgres.py."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from minions.crews.refinement import refine_decision
from minions.db.connection import tenant_scope
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.orders.approval_store import (
    ApprovalRecord,
    ApprovalStore,
    Revocation,
    TenantScopeError,
)
from minions.orders.identity import order_revision
from minions.orders.lineage import PriorOrder, reconcile
from minions.orders.materialize import (
    ApprovalScope,
    approved_source,
    materialize,
    order_id_for,
)
from minions.tasks.store import TaskStore

T = "11111111-1111-4111-8111-111111111111"
P = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"
NOW = datetime(2026, 12, 29, 23, 0, tzinfo=UTC)


def plan(**over: object) -> StructuredSprintPlan:
    base: dict[str, object] = {
        "goal": "Ship tally v2",
        "features": [
            PlanItem(
                title="Count words",
                rationale="asked",
                acceptance_criteria="cli prints",
                files=["a.go"],
            ),
            PlanItem(
                title="Big refactor",
                estimated_effort="l",
                wave=2,
                kpi="speed",
                subtasks=[PlanItem(title="Split parser"), PlanItem(title="Split printer", wave=3)],
            ),
        ],
        "bugs": [PlanItem(title="Off by one")],
    }
    base.update(over)
    return StructuredSprintPlan(**base)  # type: ignore[arg-type]


def scope(decision: str | None = None, **over: object) -> ApprovalScope:
    values: dict[str, object] = {
        "tenant_id": T,
        "project_id": P,
        "generation": 1,
        "repo": "acme/tally",
        "decision_id": decision or "44444444-4444-4444-8444-444444444444",
    }
    values.update(over)
    return ApprovalScope(**values)  # type: ignore[arg-type]


def frozen(p: StructuredSprintPlan, s: ApprovalScope | None = None):  # type: ignore[no-untyped-def]
    return materialize(p, scope=s or scope(), project="tally", sprint_number=1)


# ---------- materialize ----------


def test_the_same_approved_plan_always_gives_the_same_orders() -> None:
    a, b = frozen(plan()), frozen(plan())
    assert a.frozen == b.frozen and a.paths == b.paths and a.source_revision == b.source_revision
    assert sorted(a.paths.values()) == ["bug/0", "feature/0", "feature/1/0", "feature/1/1"]
    other = frozen(plan(), scope("55555555-5555-4555-8555-555555555555"))
    assert not set(a.paths) & set(other.paths)  # ids are per decision


def test_orders_match_what_refinement_saves_for_the_same_plan(tmp_path: Path) -> None:
    """One content function: the revision frozen at approval is the
    revision of the task refinement creates for the same item."""
    p = plan()
    decision = Decision(
        id=scope().decision_id,
        project="tally",
        type=DecisionType.FEATURE,
        summary="Sprint 1",
        rationale="x",
        proposer_role="manager",
        proposer_agent_id="manager@tally",
        status=DecisionStatus.APPROVED,
        sprint_number=1,
        structured_plan=p,
    )
    tasks = refine_decision(decision, task_store=TaskStore(tmp_path / "t.json"))
    m = frozen(p)
    assert sorted(order_revision(t) for t in tasks) == sorted(
        o.order_revision for o in m.frozen.orders
    )
    # Subtasks carry the parent's title, wave and KPI in both.
    assert {t.title for t in tasks} >= {
        "[Big refactor] Split parser",
        "[Big refactor] Split printer",
    }


def test_changing_one_item_changes_only_that_order() -> None:
    a = frozen(plan())
    changed = plan(bugs=[PlanItem(title="Off by two")])
    b = frozen(changed)
    assert a.frozen.approved_revision != b.frozen.approved_revision
    assert a.source_revision != b.source_revision
    by_a, by_b = a.frozen.by_order(), b.frozen.by_order()
    assert set(by_a) == set(by_b)  # same positions, same slots
    diff = [k for k in by_a if by_a[k].order_revision != by_b[k].order_revision]
    assert [a.paths[k] for k in diff] == ["bug/0"]


def test_over_decomposed_plans_use_parent_items_as_refinement_does() -> None:
    many = [PlanItem(title=f"s{i}") for i in range(9)]
    m = frozen(plan(features=[PlanItem(title="Huge", subtasks=many)]))
    assert sorted(m.paths.values()) == ["bug/0", "feature/0"]


def test_a_plan_with_no_orders_and_bad_scopes_are_refused() -> None:
    with pytest.raises(ValueError, match="no orders"):
        frozen(StructuredSprintPlan(goal="nothing"))
    for bad in ({"generation": True}, {"generation": 0}, {"repo": "not a repo"},
                {"decision_id": "d-1"}, {"tenant_id": "x"}):  # fmt: skip
        with pytest.raises(ValueError):
            scope(**bad)
    assert scope(repo="Acme/Tally.git").repo == "acme/tally"
    with pytest.raises(ValueError):
        order_id_for(scope().decision_id, "")


# ---------- lineage ----------


def prior(order, state: str, epoch: str = "e1", evidence: tuple[str, ...] = ()) -> PriorOrder:  # type: ignore[no-untyped-def]
    return PriorOrder(identity=order, epoch=epoch, state=state, evidence=evidence)  # type: ignore[arg-type]


def test_reapproval_with_a_sibling_added_carries_and_never_opens_twice() -> None:
    first = frozen(plan())
    again = frozen(plan(docs=[PlanItem(title="Readme")]))
    assert first.frozen.approved_revision != again.frozen.approved_revision
    old = {first.paths[k]: o for k, o in first.frozen.by_order().items()}
    r = reconcile(
        [prior(old["feature/0"], "pr_opened", evidence=("acme/tally#7",)),
         prior(old["bug/0"], "held_owner")],
        again.frozen,
    )  # fmt: skip
    by_path = {again.paths[p.order.order_id]: p for p in r.orders}
    assert by_path["feature/0"].action == "carry" and by_path["feature/0"].may_open is False
    assert by_path["feature/0"].carried[0].evidence == ("acme/tally#7",)
    assert by_path["bug/0"].action == "carry"  # the hold carries, never cleared
    assert by_path["docs/0"].action == "admit"
    assert r.withdrawn == ()


def test_live_work_is_reconciled_before_anything_new_is_authorized() -> None:
    first, again = frozen(plan()), frozen(plan())
    o = first.frozen.orders[0]
    r = reconcile([prior(o, "uncertain")], again.frozen)
    plan_for = {p.order.order_id: p for p in r.orders}[o.order_id]
    assert plan_for.action == "reconcile_first" and plan_for.blocked_by[0].state == "uncertain"


def test_changed_content_reconciles_the_old_slot_before_replacing() -> None:
    first = frozen(plan())
    changed = frozen(plan(bugs=[PlanItem(title="Off by two")]))
    bug_old = next(o for k, o in first.frozen.by_order().items() if first.paths[k] == "bug/0")
    for state, action in (("pr_opened", "reconcile_then_replace"), ("attempting", "reconcile_then_replace"),
                          ("closed", "replace"), ("held_owner", "replace")):  # fmt: skip
        r = reconcile([prior(bug_old, state)], changed.frozen)
        got = {p.order.order_id: p for p in r.orders}[bug_old.order_id]
        assert got.action == action, state
        assert got.carried == ()  # old content's evidence never becomes the new order's


def test_withdrawn_orders_and_foreign_records() -> None:
    first = frozen(plan())
    smaller = frozen(plan(bugs=[]))
    bug_old = next(o for k, o in first.frozen.by_order().items() if first.paths[k] == "bug/0")
    r = reconcile([prior(bug_old, "pr_opened")], smaller.frozen)
    assert [(p.identity.order_id, w) for p, w in r.withdrawn] == [
        (bug_old.order_id, "reconcile_then_withdraw")
    ]
    r = reconcile([prior(bug_old, "closed")], smaller.frozen)
    assert r.withdrawn[0][1] == "withdraw"
    foreign = frozen(plan(), scope(generation=2)).frozen.orders[0]
    with pytest.raises(ValueError, match="another tenant"):
        reconcile([prior(foreign, "pr_opened")], first.frozen)
    with pytest.raises(ValueError, match="epoch"):
        reconcile([prior(first.frozen.orders[0], "pr_opened", epoch="")], first.frozen)


# ---------- store (JSON) ----------


def record(store: ApprovalStore, p: StructuredSprintPlan, at: datetime = NOW, by: str = "owner"):  # type: ignore[no-untyped-def]
    m = frozen(p)
    data, _ = approved_source(p)
    return store.record(scope(), m, data, approved_at=at, approved_by=by)


def test_record_is_idempotent_and_numbered(tmp_path: Path) -> None:
    s = ApprovalStore(tmp_path / "a.json")
    first, res = record(s, plan())
    assert res == "written" and first.sequence == 1 and first.supersedes is None
    again, res = record(s, plan())
    assert res == "duplicate" and again.epoch == first.epoch
    second, res = record(s, plan(bugs=[PlanItem(title="Off by two")]), NOW + timedelta(hours=1))
    assert second.sequence == 2 and second.supersedes == first.epoch
    assert s.current(T, scope().decision_id) == second
    assert [r.sequence for r in s.history(T, scope().decision_id)] == [1, 2]


def test_revoked_latest_leaves_no_current_and_reapproval_is_a_new_epoch(tmp_path: Path) -> None:
    s = ApprovalStore(tmp_path / "a.json")
    first, _ = record(s, plan())
    second, _ = record(s, plan(bugs=[]), NOW + timedelta(hours=1))
    rev = Revocation(tenant_id=T, epoch=second.epoch, revoked_at=NOW + timedelta(hours=2),
                     revoked_by="owner", reason="wrong plan")  # fmt: skip
    assert s.revoke(rev) == "written" and s.revoke(rev) == "duplicate"
    assert s.current(T, scope().decision_id) is None  # the first is never resurrected
    # The same content as the first, approved again: a new event, a new epoch.
    third, res = record(s, plan(), NOW + timedelta(hours=3))
    assert res == "written" and third.epoch not in {first.epoch, second.epoch}
    assert third.approved_revision == first.approved_revision
    assert s.current(T, scope().decision_id) == third
    with pytest.raises(ValueError, match="no such approval"):
        s.revoke(rev.model_copy(update={"epoch": str(uuid4())}))


def test_store_refuses_mismatched_sources_and_other_tenants(tmp_path: Path) -> None:
    s = ApprovalStore(tmp_path / "a.json")
    m = frozen(plan())
    wrong, _ = approved_source(plan(bugs=[]))
    with pytest.raises(ValueError, match="does not match"):
        s.record(scope(), m, wrong, approved_at=NOW, approved_by="owner")
    with pytest.raises(ValueError, match="timezone"):
        record(s, plan(), datetime(2026, 12, 29, 23, 0))
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        record(s, plan())
    record(s, plan())
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        s.history(T, scope().decision_id)


def test_a_stored_record_is_checked_whole_on_read(tmp_path: Path) -> None:
    s = ApprovalStore(tmp_path / "a.json")
    rec, _ = record(s, plan())
    data = rec.model_dump(mode="json")
    # A changed plan, a moved order and a foreign order are all refused.
    bad_plan = {**data, "approved_plan": {**data["approved_plan"], "goal": "other"}}
    with pytest.raises(ValueError, match="approved source"):
        ApprovalRecord.model_validate(bad_plan)
    paths = dict(data["paths"])
    k1, k2 = list(paths)[:2]
    paths[k1], paths[k2] = paths[k2], paths[k1]
    with pytest.raises(ValueError, match="not the order"):
        ApprovalRecord.model_validate({**data, "paths": paths})
    orders = [dict(o) for o in data["orders"]]
    orders[0]["generation"] = 2
    with pytest.raises(ValueError, match="outside"):
        ApprovalRecord.model_validate({**data, "orders": orders})
    with pytest.raises(ValueError, match="supersedes"):
        ApprovalRecord.model_validate({**data, "sequence": 2})
