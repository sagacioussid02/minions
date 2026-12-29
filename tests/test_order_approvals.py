"""T-2 step 2 (#751): orders frozen from the approved plan, lineage and the
approved plan store with its authorization epoch. Dark: nothing calls these
yet. Native Postgres coverage is in test_order_approvals_postgres.py."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from minions.crews.refinement import refine_decision
from minions.db.connection import tenant_scope
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.orders.approval_store import (
    ApprovalConflictError,
    ApprovalRecord,
    ApprovalStore,
    ChainError,
    Revocation,
    StaleApprovalError,
    TenantScopeError,
)
from minions.orders.identity import FrozenPlan, order_revision
from minions.orders.lineage import PriorOrder, reconcile
from minions.orders.materialize import (
    ApprovalScope,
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

E1 = "aaaaaaaa-0000-4000-8000-000000000001"


def prior(
    order, state: str, *, epoch: str = E1, pr: str | None = None, attempts=(), resolution=None
) -> PriorOrder:  # type: ignore[no-untyped-def]
    return PriorOrder(
        identity=order,
        epoch=epoch,
        state=state,
        opened_pr=pr,
        attempts=attempts,
        resolution=resolution,
    )  # type: ignore[arg-type]


def slot(m, path: str):  # type: ignore[no-untyped-def]
    return next(o for k, o in m.frozen.by_order().items() if m.paths[k] == path)


def test_reapproval_with_a_sibling_added_carries_and_never_opens_twice() -> None:
    first = frozen(plan())
    again = frozen(plan(docs=[PlanItem(title="Readme")]))
    assert first.frozen.approved_revision != again.frozen.approved_revision
    r = reconcile(
        [prior(slot(first, "feature/0"), "pr_opened", pr="acme/tally#7"),
         prior(slot(first, "bug/0"), "held_owner")],
        again.frozen,
    )  # fmt: skip
    by_path = {again.paths[p.order.order_id]: p for p in r.orders}
    f = by_path["feature/0"]
    assert (f.action, f.admissible_now, f.initial_open_after_reconcile) == ("carry", False, False)
    assert f.carried[0].opened_pr == "acme/tally#7"
    b = by_path["bug/0"]  # the hold carries; it is never authorization to pay
    assert (b.action, b.admissible_now) == ("carry", False)
    assert (by_path["docs/0"].action, by_path["docs/0"].admissible_now) == ("admit", True)
    assert r.withdrawn == ()


def test_a_pr_is_terminal_proof_whatever_the_state_says() -> None:
    """Dot #786 r1: held/closed/owner-action with a PR must not reopen."""
    first, again = frozen(plan()), frozen(plan())
    o = slot(first, "feature/0")
    for state in ("held_owner", "owner_action_required", "closed"):
        got = reconcile([prior(o, state, pr="acme/tally#7")], again.frozen).orders
        mine = next(p for p in got if p.order.order_id == o.order_id)
        assert mine.admissible_now is False and mine.initial_open_after_reconcile is False, state


def test_live_or_unexplained_work_is_never_admissible_now() -> None:
    first, again = frozen(plan()), frozen(plan())
    o = slot(first, "feature/0")
    for state in ("uncertain", "attempting", "machinery", "closed"):
        got = reconcile([prior(o, state)], again.frozen).orders
        mine = next(p for p in got if p.order.order_id == o.order_id)
        assert (mine.action, mine.admissible_now) == ("reconcile_first", False), state
        assert mine.initial_open_after_reconcile is True  # no PR yet


def test_changed_content_replaces_now_only_over_proven_resolved_work() -> None:
    """Dot #786 r2 item 2: absence of a PR reference is not proof."""
    first = frozen(plan())
    changed = frozen(plan(bugs=[PlanItem(title="Off by two")]))
    old = slot(first, "bug/0")
    cases = [
        (prior(old, "pr_opened", pr="acme/tally#9"), "reconcile_then_replace", False),
        (prior(old, "attempting"), "reconcile_then_replace", False),
        (prior(old, "held_owner", pr="acme/tally#9"), "reconcile_then_replace", False),
        (prior(old, "closed", pr="acme/tally#9"), "reconcile_then_replace", False),
        (prior(old, "closed"), "reconcile_then_replace", False),
        (prior(old, "closed", attempts=("prior-attempt",)), "reconcile_then_replace", False),
        (prior(old, "held_owner", attempts=("prior-attempt",)), "reconcile_then_replace", False),
        (prior(old, "owner_action_required"), "reconcile_then_replace", False),
        (prior(old, "closed", resolution="never_started"), "replace", True),
        (prior(old, "owner_action_required", resolution="never_started"), "replace", True),
        (prior(old, "held_owner", attempts=("a1",), resolution="reconciled"), "replace", True),
    ]
    for p, action, now in cases:
        got = next(
            x for x in reconcile([p], changed.frozen).orders if x.order.order_id == old.order_id
        )
        assert (got.action, got.admissible_now) == (action, now), (
            p.state,
            p.attempts,
            p.resolution,
        )
        assert got.carried == ()  # old content's evidence never becomes the new order's
    # Unrelated new slots are not held by an unresolved old one.
    more = frozen(plan(bugs=[PlanItem(title="Off by two")], docs=[PlanItem(title="Readme")]))
    got = reconcile([prior(old, "closed")], more.frozen).orders
    assert [x.admissible_now for x in got if more.paths[x.order.order_id] == "docs/0"] == [True]


def test_contradictory_or_shared_evidence_is_refused() -> None:
    """Dot #786 r2 item 1: no double credit."""
    first, again = frozen(plan()), frozen(plan())
    a, b = slot(first, "feature/0"), slot(first, "bug/0")
    p7 = prior(a, "pr_opened", pr="acme/tally#7", attempts=("a",))
    # The identical report twice counts once.
    got = reconcile([p7, p7], again.frozen).orders
    assert len(next(x for x in got if x.order.order_id == a.order_id).carried) == 1
    E2 = "aaaaaaaa-0000-4000-8000-000000000002"
    for bad in (
        [p7, prior(a, "pr_opened", pr="acme/tally#8", attempts=("a",))],  # same order/epoch
        [p7, prior(a, "pr_opened", epoch=E2, pr="acme/tally#8")],  # one lineage, two PRs
        [p7, prior(b, "pr_opened", pr="acme/tally#7")],  # one PR, two orders
        [p7, prior(b, "closed", attempts=("a",))],  # one attempt, two orders
    ):
        with pytest.raises(ValueError):
            reconcile(bad, again.frozen)
    # One order under one epoch has one revision, and one epoch one plan (Dot r3).
    rev_a = slot(first, "bug/0")
    rev_b = slot(frozen(plan(bugs=[PlanItem(title="Off by two")])), "bug/0")
    third = frozen(plan(bugs=[PlanItem(title="Off by three")]))
    with pytest.raises(ValueError, match="different evidence|two different approved plans"):
        reconcile(
            [prior(rev_a, "closed", resolution="never_started"),
             prior(rev_b, "closed", resolution="never_started")],
            third.frozen,
        )  # fmt: skip
    other_plan = frozen(plan(docs=[PlanItem(title="Readme")]))
    with pytest.raises(ValueError, match="two different approved plans"):
        reconcile([prior(a, "closed"), prior(slot(other_plan, "docs/0"), "closed")], again.frozen)
    # The same lineage across approvals with the same exact proof carries.
    same = prior(a, "pr_opened", epoch=E2, pr="acme/tally#7", attempts=("a",))
    got = reconcile([p7, same], again.frozen).orders
    assert len(next(x for x in got if x.order.order_id == a.order_id).carried) == 2


def test_withdrawn_orders_foreign_records_and_bad_inputs_are_refused() -> None:
    first = frozen(plan())
    smaller = frozen(plan(bugs=[]))
    old = slot(first, "bug/0")
    r = reconcile([prior(old, "pr_opened", pr="acme/tally#1")], smaller.frozen)
    assert [(p.identity.order_id, w) for p, w in r.withdrawn] == [
        (old.order_id, "reconcile_then_withdraw")
    ]
    assert (
        reconcile([prior(old, "closed")], smaller.frozen).withdrawn[0][1]
        == "reconcile_then_withdraw"
    )
    proven = prior(old, "closed", resolution="never_started")
    assert reconcile([proven], smaller.frozen).withdrawn[0][1] == "withdraw"
    foreign = frozen(plan(), scope(generation=2)).frozen.orders[0]
    with pytest.raises(ValueError, match="another tenant"):
        reconcile([prior(foreign, "closed")], first.frozen)
    o = first.frozen.orders[0]
    for bad in (
        lambda: prior(o, "bogus"),
        lambda: prior(o, "closed", epoch="e1"),
        lambda: prior(o, "closed", epoch=E1.upper()),
        lambda: prior(o, "pr_opened"),  # an opened state needs its PR
        lambda: prior(o, "closed", pr="other/repo#3"),
        lambda: prior(o, "closed", pr="acme/tally#0"),
        lambda: PriorOrder(identity=o, epoch=E1, state="closed", attempts=("a", "a")),
        lambda: prior(o, "owner_action_required", attempts=("a",)),
        lambda: prior(o, "closed", attempts=("a",), resolution="never_started"),
        lambda: prior(o, "attempting", resolution="reconciled"),
        lambda: prior(o, "closed", pr="acme/tally#3", resolution="reconciled"),
        lambda: prior(o, "closed", resolution="maybe"),
    ):
        with pytest.raises(ValueError):
            bad()
    dup = FrozenPlan(approved_revision=first.frozen.approved_revision,
                     orders=(first.frozen.orders[0], first.frozen.orders[0]))  # fmt: skip
    with pytest.raises(ValueError):
        reconcile([], dup)
    fake = FrozenPlan(approved_revision="f" * 64, orders=first.frozen.orders)
    with pytest.raises(ValueError):
        reconcile([], fake)


# ---------- store (JSON) ----------

EV1, EV2, EV3 = (str(uuid4()) for _ in range(3))


def record(store: ApprovalStore, p: StructuredSprintPlan, *, event: str = EV1, at: datetime = NOW,
           by: str = "owner", s: ApprovalScope | None = None, war_room_id: str | None = None):  # type: ignore[no-untyped-def]  # fmt: skip
    return store.record(s or scope(), p, war_room_id=war_room_id, approval_event_id=event,
                        approved_at=at, approved_by=by)  # fmt: skip


def test_record_is_idempotent_by_event_and_numbered(tmp_path: Path) -> None:
    st = ApprovalStore(tmp_path / "a.json")
    first, res = record(st, plan())
    assert res == "written" and first.sequence == 1 and first.supersedes is None
    # The same event at the same instant written in another offset: one event.
    again, res = record(st, plan(), at=NOW.astimezone(timezone(timedelta(hours=-7))))
    assert res == "duplicate" and again.epoch == first.epoch
    second, res = record(
        st, plan(bugs=[PlanItem(title="Off by two")]), event=EV2, at=NOW + timedelta(hours=1)
    )
    assert second.sequence == 2 and second.supersedes == first.epoch
    assert st.current(T, scope().decision_id) == second
    assert [r.sequence for r in st.history(T, scope().decision_id)] == [1, 2]


def test_one_event_with_other_content_or_scope_is_a_conflict(tmp_path: Path) -> None:
    """Dot #786 r1 item 2."""
    st = ApprovalStore(tmp_path / "a.json")
    record(st, plan())
    with pytest.raises(ApprovalConflictError):
        record(st, plan(goal="another goal"))  # goal-only change, same event
    with pytest.raises(ApprovalConflictError):
        record(st, plan(), s=scope(project_id=OTHER))
    with pytest.raises(ApprovalConflictError):
        record(st, plan(), by="someone else")
    with pytest.raises(ApprovalConflictError, match="another scope"):
        record(st, plan(), event=EV2, at=NOW + timedelta(hours=1), s=scope(generation=2))
    with pytest.raises(ApprovalConflictError, match="another scope"):
        record(st, plan(), event=EV2, at=NOW + timedelta(hours=1), s=scope(repo="acme/other"))
    assert len(st.history(T, scope().decision_id)) == 1


def test_delayed_or_revoked_events_never_become_current(tmp_path: Path) -> None:
    st = ApprovalStore(tmp_path / "a.json")
    first, _ = record(st, plan(), event=EV1, at=NOW + timedelta(minutes=10))
    rev = Revocation(tenant_id=T, epoch=first.epoch, revoked_at=NOW + timedelta(minutes=20),
                     revoked_by="owner", reason="wrong plan")  # fmt: skip
    assert st.revoke(scope().decision_id, rev) == "written"
    assert st.revoke(scope().decision_id, rev) == "duplicate"
    with pytest.raises(ApprovalConflictError):
        st.revoke(scope().decision_id, rev.model_copy(update={"reason": "other"}))
    # A delayed older event (t0) after the newer one was revoked: refused.
    with pytest.raises(StaleApprovalError):
        record(st, plan(), event=EV2, at=NOW)
    # Replaying the revoked event is a duplicate, not new consent.
    again, res = record(st, plan(), event=EV1, at=NOW + timedelta(minutes=10))
    assert res == "duplicate" and st.current(T, scope().decision_id) is None
    # An explicit later re-approval of the same content is a new epoch.
    third, res = record(st, plan(), event=EV3, at=NOW + timedelta(minutes=30))
    assert res == "written" and third.epoch != first.epoch
    assert third.approved_revision == first.approved_revision
    assert st.current(T, scope().decision_id) == third
    with pytest.raises(ValueError, match="no such approval"):
        st.revoke(scope().decision_id, rev.model_copy(update={"epoch": str(uuid4())}))
    with pytest.raises(ValueError, match="before its approval"):
        st.revoke(scope().decision_id, rev.model_copy(update={"epoch": third.epoch}))


def test_store_refuses_naive_times_and_other_tenants(tmp_path: Path) -> None:
    st = ApprovalStore(tmp_path / "a.json")
    with pytest.raises(ValueError, match="timezone"):
        record(st, plan(), at=datetime(2026, 12, 29, 23, 0))
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        record(st, plan())
    record(st, plan())
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        st.history(T, scope().decision_id)


def test_a_stored_record_is_checked_whole_on_read(tmp_path: Path) -> None:
    """Dot #786 r1 items 1 and 3: tampered sources, orders, keys and links."""
    st = ApprovalStore(tmp_path / "a.json")
    rec, _ = record(st, plan())
    data = rec.model_dump(mode="json")
    other = frozen(plan(bugs=[PlanItem(title="change credentials")]))
    # Orders and positions of another plan under the approved source.
    swapped = {**data, "orders": [o.model_dump() for o in other.frozen.orders],
               "paths": other.paths, "approved_revision": other.frozen.approved_revision}  # fmt: skip
    with pytest.raises(ValueError, match="approved source gives"):
        ApprovalRecord.model_validate(swapped)
    with pytest.raises(ValueError, match="source does not match"):
        ApprovalRecord.model_validate({**data, "source": {**data["source"], "war_room_id": "w1"}})
    with pytest.raises(ValueError, match="idempotency key"):
        ApprovalRecord.model_validate({**data, "idempotency_key": "0" * 64})
    with pytest.raises(ValueError, match="supersedes"):
        ApprovalRecord.model_validate({**data, "sequence": 2})
    # A chain whose link points nowhere does not verify on read.
    second, _ = record(st, plan(bugs=[]), event=EV2, at=NOW + timedelta(hours=1))
    raw = json.loads((tmp_path / "a.json").read_text())
    raw["approvals"][1]["supersedes"] = str(uuid4())
    (tmp_path / "a.json").write_text(json.dumps(raw))
    with pytest.raises(ChainError):
        st.current(T, scope().decision_id)


def test_war_room_id_is_part_of_the_recorded_source(tmp_path: Path) -> None:
    p = plan(features=[PlanItem(title="Fix outage", war_room_priority="P0")])
    st = ApprovalStore(tmp_path / "a.json")
    rec, _ = record(st, p, war_room_id="wr-1")
    assert rec.source["war_room_id"] == "wr-1"
    plain = frozen(p)
    assert rec.approved_revision != plain.frozen.approved_revision  # war room id is content
