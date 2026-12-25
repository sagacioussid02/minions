"""Feedback consumption gate (delivery-floor-owner-feedback task 5, D6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.crews import planning
from minions.crews.planning import _sprint_context_block, run_planning_crew
from minions.models.manifest import load_manifest
from minions.models.question import QuestionRecord, QuestionStatus
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.questions.feedback import (
    FeedbackItem,
    consumed_feedback_ids,
    feedback_context_block,
    feedback_items,
    feedback_items_for,
    feedback_violations,
    latest_feedback,
    look_into_id,
    repair_id,
    stamp_feedback,
)
from minions.questions.store import QuestionStore

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
TASK_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
TASK_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
REPO_ROOT = Path(__file__).resolve().parents[1]


def review(
    *,
    thumbs: dict[str, str] | None = None,
    look_into: str = "",
    answered_at: datetime | None = NOW,
    project: str = "demo",
    status: QuestionStatus = QuestionStatus.ANSWERED,
) -> QuestionRecord:
    q = QuestionRecord(
        project=project,
        asker_role="crew",
        asker_agent_id=f"crew@{project}",
        target_role="operator",
        question="Your take?",
        kind="sprint_review",
        status=status,
        answered_at=answered_at,
        created_at=NOW - timedelta(days=1),
    )
    q.approval_revision = {"thumbs": thumbs or {}, "look_into": look_into}
    q.filed_snapshot = {
        "orders": [
            {"task_id": TASK_A, "title": "Ship tally", "pr_number": 7, "pr_url": None},
            {"task_id": TASK_B, "title": "Fix totals", "pr_number": 8, "pr_url": None},
        ]
    }
    return q


def _plan(*items: PlanItem, **kw: Any) -> StructuredSprintPlan:
    return StructuredSprintPlan(goal="g", features=list(items), **kw)


# --- item derivation + the id scheme ------------------------------------------


def test_id_scheme_is_pinned_to_the_review_record() -> None:
    q = review(thumbs={TASK_A: "down"}, look_into="check the export flow\nspeed up CI")
    items = feedback_items(q)
    assert [i.id for i in items] == [
        look_into_id(q.id, 0),
        look_into_id(q.id, 1),
        repair_id(q.id, TASK_A),
    ]
    assert items[0].id == f"{q.id}:look-into:0"
    assert items[2].id == f"{q.id}:repair:{TASK_A}"
    assert items[0].text == "check the export flow"
    assert items[1].text == "speed up CI"
    assert items[2].kind == "repair" and items[2].task_id == TASK_A
    assert "Ship tally" in items[2].text and "PR #7" in items[2].text


def test_thumbs_up_and_unmentioned_orders_make_no_repair_item() -> None:
    q = review(thumbs={TASK_A: "up"})
    assert feedback_items(q) == []
    # a thumbs-down for a task outside the shipped snapshot is not an item
    q2 = review(thumbs={"cccccccc-cccc-cccc-cccc-cccccccccccc": "down"})
    assert feedback_items(q2) == []


def test_unanswered_or_other_kind_records_carry_no_items() -> None:
    assert feedback_items(review(status=QuestionStatus.OPEN, look_into="x")) == []
    other = review(look_into="x")
    other.kind = "merge_pr"  # type: ignore[assignment]
    assert feedback_items(other) == []
    bare = review()
    bare.approval_revision = None
    assert feedback_items(bare) == []


def test_latest_answered_review_wins_wholesale() -> None:
    older = review(look_into="old steer", answered_at=NOW - timedelta(days=7))
    newer = review(look_into="new steer", answered_at=NOW)
    unanswered = review(look_into="never mind", status=QuestionStatus.OPEN, answered_at=None)
    other_project = review(look_into="not ours", project="other", answered_at=NOW)
    items = latest_feedback([older, unanswered, newer, other_project], "demo")
    assert [i.text for i in items] == ["new steer"]
    assert items[0].id == look_into_id(newer.id, 0)
    assert latest_feedback([], "demo") == []


def test_items_for_store_never_raises(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "q.json")
    q = review(look_into="look into exports")
    store.save(q)
    assert [i.text for i in feedback_items_for(store, "demo")] == ["look into exports"]
    assert feedback_items_for(store, "other") == []
    assert feedback_items_for(None, "demo") == []
    assert feedback_items_for(object(), "demo") == []


# --- PlanItem / plan fields -----------------------------------------------------


def test_plan_item_addresses_feedback_parsing() -> None:
    assert PlanItem(title="x", addresses_feedback="abc").addresses_feedback == ["abc"]
    assert PlanItem(title="x", addresses_feedback=[" a ", "", "b"]).addresses_feedback == ["a", "b"]
    assert PlanItem(title="x").addresses_feedback == []
    plan = StructuredSprintPlan.model_validate_json(
        '{"goal": "g", "features": [{"title": "x", "addresses_feedback": ["q:look-into:0"]}],'
        ' "feedback_responses": {"q:repair:t": "not doing it: out of scope"}}'
    )
    assert plan.features[0].addresses_feedback == ["q:look-into:0"]
    assert plan.feedback_responses == {"q:repair:t": "not doing it: out of scope"}
    # malformed responses are dropped, never a failed plan
    bad = StructuredSprintPlan.model_validate({"goal": "g", "feedback_responses": ["nope"]})
    assert bad.feedback_responses == {}


# --- the consumption rule -------------------------------------------------------


def _items() -> list[FeedbackItem]:
    q = review(thumbs={TASK_A: "down"}, look_into="check the export flow")
    return feedback_items(q)


def test_plan_consuming_every_item_passes() -> None:
    items = _items()
    look, repair = items
    plan = _plan(
        PlanItem(title="check exports", addresses_feedback=[look.id]),
        PlanItem(title="repair tally", addresses_feedback=[repair.id]),
    )
    assert feedback_violations(plan, items) == []
    assert consumed_feedback_ids(plan) == {look.id, repair.id}


def test_thumbs_down_repair_consumed_by_order_or_po_response() -> None:
    [repair] = [i for i in _items() if i.kind == "repair"]
    by_order = _plan(PlanItem(title="repair it", addresses_feedback=[repair.id]))
    assert feedback_violations(by_order, [repair]) == []
    by_response = _plan(
        PlanItem(title="unrelated"),
        feedback_responses={repair.id: "Not a defect: the owner misread the total."},
    )
    assert feedback_violations(by_response, [repair]) == []
    # silence consumes nothing
    silent = _plan(PlanItem(title="unrelated"))
    [v] = feedback_violations(silent, [repair])
    assert repair.id in v


def test_subtask_naming_an_item_consumes_it() -> None:
    [look] = [i for i in _items() if i.kind == "look_into"]
    parent = PlanItem(
        title="parent", subtasks=[PlanItem(title="sub", addresses_feedback=[look.id])]
    )
    assert feedback_violations(_plan(parent), [look]) == []


def test_missing_item_is_a_violation_and_stamps_not_drops() -> None:
    items = _items()
    look, repair = items
    plan = _plan(PlanItem(title="check exports", addresses_feedback=[look.id]))
    violations = feedback_violations(plan, items)
    assert len(violations) == 1 and repair.id in violations[0]
    stamped = stamp_feedback(plan, items)
    assert stamped.feedback_unaddressed == [f"Not addressed: {repair.text} ({repair.id})"]
    # the consumed item is not stamped, and the plan keeps its items
    assert stamped.total_items() == 1
    md = stamped.render_markdown()
    assert "### Owner feedback not addressed" in md
    assert "Not addressed:" in md and repair.text in md
    # a fully consumed plan is left alone
    full = _plan(
        PlanItem(title="a", addresses_feedback=[look.id]),
        PlanItem(title="b", addresses_feedback=[repair.id]),
    )
    assert stamp_feedback(full, items).feedback_unaddressed == []


def test_proposal_rendering_shows_mapping_and_responses() -> None:
    items = _items()
    look, repair = items
    plan = _plan(
        PlanItem(title="check exports", addresses_feedback=[look.id]),
        feedback_responses={repair.id: "Fixed already by PR #9."},
    )
    md = plan.render_markdown()
    assert f"_addresses feedback_: {look.id}" in md
    assert "### Owner feedback responses" in md
    assert f"- {repair.id}: Fixed already by PR #9." in md


def test_context_block_lists_every_item() -> None:
    items = _items()
    block = feedback_context_block(items)
    for item in items:
        assert item.id in block and item.text in block
    assert feedback_context_block([]) == ""
    ctx = _sprint_context_block(3, feedback_note=block)
    assert "## Owner feedback" in ctx


# --- the planning pipeline: violation → retry → stamp ---------------------------


def _crew(monkeypatch: pytest.MonkeyPatch, first: str, retry: str) -> Any:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **kwargs: first)
    seen: dict[str, Any] = {}

    def fake_retry(**kwargs: Any) -> str:
        seen["violations"] = kwargs["violations"]
        return retry

    monkeypatch.setattr(planning, "_retry_manager_synthesis", fake_retry)
    return manifest, seen


def test_missing_item_triggers_retry_and_retry_can_consume(monkeypatch: pytest.MonkeyPatch) -> None:
    items = _items()
    look, repair = items
    first = '{"goal":"g","docs":[{"title":"Unrelated docs"}]}'
    retry = (
        '{"goal":"g","docs":[{"title":"Unrelated docs"}],'
        f'"bugs":[{{"title":"Repair tally","addresses_feedback":["{repair.id}"]}}],'
        f'"feedback_responses":{{"{look.id}":"Already covered by the docs item."}}}}'
    )
    manifest, seen = _crew(monkeypatch, first, retry)
    decision = run_planning_crew(manifest, dry_run=False, api_key="test", feedback=items)
    assert any(repair.id in v for v in seen["violations"])
    assert decision.structured_plan is not None
    assert decision.structured_plan.feedback_unaddressed == []
    assert decision.structured_plan.bugs[0].addresses_feedback == [repair.id]


def test_still_missing_after_retry_is_stamped_not_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = _items()
    look, repair = items
    text = '{"goal":"g","docs":[{"title":"Unrelated docs"}]}'
    manifest, _seen = _crew(monkeypatch, text, text)
    decision = run_planning_crew(manifest, dry_run=False, api_key="test", feedback=items)
    plan = decision.structured_plan
    assert plan is not None
    assert plan.feedback_unaddressed == [
        f"Not addressed: {look.text} ({look.id})",
        f"Not addressed: {repair.text} ({repair.id})",
    ]
    assert decision.diff_or_plan is not None
    assert "Owner feedback not addressed" in decision.diff_or_plan


def test_no_feedback_means_no_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = load_manifest(REPO_ROOT / "projects" / "demo.yaml")
    monkeypatch.setattr(
        planning,
        "_run_debate_planning_pipeline",
        lambda **kwargs: '{"goal":"g","docs":[{"title":"Guide"}]}',
    )
    decision = run_planning_crew(manifest, dry_run=False, api_key="test")
    assert decision.structured_plan is not None
    assert decision.structured_plan.feedback_unaddressed == []
