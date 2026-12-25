"""StructuredSprintPlan parsing + rendering tests.

Phase 1 of openspec/sprint-tasks-memory: the planning crew produces a
typed structured plan (JSON), parsed with retries + fallback. These tests
cover the parser and the back-compat markdown renderer that fills the
legacy `diff_or_plan` field.
"""

from __future__ import annotations

import pytest

from minions.crews.planning import _parse_structured_plan
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan, WorkCheck


def test_render_markdown_includes_all_sections() -> None:
    plan = StructuredSprintPlan(
        goal="Ship audit log v2",
        features=[
            PlanItem(
                title="Search endpoint",
                rationale="ops asked",
                acceptance_criteria="paginates",
                estimated_effort="m",
                suggested_owner_role="engineer",
            )
        ],
        bugs=[PlanItem(title="Cron noise", estimated_effort="s")],
        ops=[PlanItem(title="Promote staging", estimated_effort="m")],
        risks=["Postgres FTS index migration is unfamiliar territory"],
    )
    md = plan.render_markdown()
    assert "Sprint goal" in md
    assert "Ship audit log v2" in md
    assert "Features (1)" in md
    assert "Bugs (1)" in md
    assert "Ops (1)" in md
    assert "Tech Debt" not in md  # empty section omitted
    assert "Docs" not in md
    assert "Risks" in md
    assert "Postgres FTS" in md
    # Effort + owner pills surface in the rendered line
    assert "[m]" in md
    assert "engineer" in md


def test_render_markdown_skips_empty_sections() -> None:
    plan = StructuredSprintPlan(goal="empty")
    md = plan.render_markdown()
    assert "Features" not in md
    assert "Risks" not in md
    assert md.strip().endswith("empty")


def test_parser_accepts_bare_json() -> None:
    text = '{"goal": "g", "features": [{"title": "t"}]}'
    plan = _parse_structured_plan(text, project="Demo")
    assert plan.goal == "g"
    assert plan.features[0].title == "t"


def test_parser_strips_markdown_fences() -> None:
    text = '```json\n{"goal": "g", "bugs": [{"title": "b"}]}\n```'
    plan = _parse_structured_plan(text, project="Demo")
    assert plan.goal == "g"
    assert plan.bugs[0].title == "b"


def test_parser_trims_trailing_prose() -> None:
    text = '{"goal": "g", "features": []}\n\nThat is my plan, hope you like it!'
    plan = _parse_structured_plan(text, project="Demo")
    assert plan.goal == "g"
    assert plan.features == []


def test_parser_rejects_unstructured_output() -> None:
    text = "totally not json, just some prose about a sprint"
    with pytest.raises(ValueError, match="invalid structured sprint plan"):
        _parse_structured_plan(text, project="Demo")


def test_structured_plan_round_trips_through_decision() -> None:
    """Decision now has structured_plan; ensure pydantic round-trips it."""
    from minions.models.decision import Decision, DecisionType

    plan = StructuredSprintPlan(
        goal="goal",
        features=[PlanItem(title="f", estimated_effort="l")],
    )
    d = Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="x",
        rationale="y",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        structured_plan=plan,
        sprint_number=3,
    )
    dumped = d.model_dump(mode="json")
    assert dumped["structured_plan"]["goal"] == "goal"
    assert dumped["structured_plan"]["features"][0]["estimated_effort"] == "l"
    assert dumped["sprint_number"] == 3
    # Round-trip
    reloaded = Decision.model_validate(dumped)
    assert reloaded.structured_plan is not None
    assert reloaded.structured_plan.features[0].title == "f"
    assert reloaded.sprint_number == 3


def test_render_markdown_includes_discussion_section() -> None:
    plan = StructuredSprintPlan(
        goal="ship audit log v2",
        features=[PlanItem(title="search endpoint")],
        discussion=[
            "PO raised the mobile add-to-cart item; Principal agreed.",
            "DevOps pushed CI cleanup; Engineer said the lint failures aren't blocking — dropped.",
            "Principal proposed splitting 'Stripe totals' into 3 subtasks — accepted.",
        ],
    )
    md = plan.render_markdown()
    assert "### Discussion" in md
    assert "PO raised the mobile add-to-cart" in md
    assert "splitting 'Stripe totals' into 3 subtasks" in md


def test_planitem_subtasks_round_trip_through_decision() -> None:
    """Recursive PlanItem.subtasks survive pydantic dump/validate."""
    from minions.models.decision import Decision, DecisionType

    plan = StructuredSprintPlan(
        goal="g",
        features=[
            PlanItem(
                title="big feature",
                estimated_effort="l",
                subtasks=[
                    PlanItem(title="step 1", estimated_effort="s"),
                    PlanItem(title="step 2", estimated_effort="s"),
                ],
            ),
        ],
    )
    d = Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="x",
        rationale="y",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        structured_plan=plan,
        sprint_number=3,
    )
    dumped = d.model_dump(mode="json")
    reloaded = Decision.model_validate(dumped)
    assert reloaded.structured_plan is not None
    feat = reloaded.structured_plan.features[0]
    assert len(feat.subtasks) == 2
    assert feat.subtasks[0].title == "step 1"


def _well_composed_plan() -> StructuredSprintPlan:
    return StructuredSprintPlan(
        goal="g",
        features=[PlanItem(title="f", estimated_effort="m")],
        tech_debt=[PlanItem(title="t", estimated_effort="s")],
        ops=[PlanItem(title="o", estimated_effort="s")],
        docs=[PlanItem(title="d", estimated_effort="xs")],
        bugs=[PlanItem(title="b", estimated_effort="s")],
    )


def test_validate_composition_passes_on_well_formed_plan() -> None:
    assert _well_composed_plan().validate_composition() == []


def test_validate_composition_flags_missing_categories() -> None:
    plan = StructuredSprintPlan(goal="g")
    violations = plan.validate_composition()
    joined = " ".join(violations)
    assert "feature" in joined
    assert "tech_debt" in joined
    assert "ops" in joined
    assert "docs" in joined
    assert "bugs" in joined


def test_validate_composition_flags_too_many_bugs() -> None:
    plan = _well_composed_plan()
    plan.bugs = [PlanItem(title=f"b{i}", estimated_effort="s") for i in range(3)]
    violations = plan.validate_composition()
    assert any("bug" in v for v in violations)


def test_plan_item_origin_defaults_to_untagged() -> None:
    # Plans written before the stamp parse with origin=None — the UI shows
    # no tag for them rather than guessing (#347 Phase 2).
    item = PlanItem(title="t")
    assert item.origin is None


def test_plan_item_origin_accepts_the_two_stamps() -> None:
    assert PlanItem(title="t", origin="instruction").origin == "instruction"
    assert PlanItem(title="t", origin="crew").origin == "crew"


def test_plan_item_origin_normalises_case_and_whitespace() -> None:
    assert PlanItem(title="t", origin=" Instruction ").origin == "instruction"
    assert PlanItem(title="t", origin="CREW").origin == "crew"


def test_plan_item_origin_drops_unrecognised_values() -> None:
    # A bad stamp must never fail the plan — it just leaves the item
    # untagged.
    assert PlanItem(title="t", origin="operator").origin is None
    assert PlanItem(title="t", origin="").origin is None


# -- work-orders-plan-gate task 1 / D1: work-order fields ---------------------


def test_work_order_fields_default_empty() -> None:
    item = PlanItem(title="t")
    assert item.symbols == []
    assert item.adds_symbols == []
    assert item.checks == []
    assert item.not_paths == []
    assert item.not_symbols == []


def test_legacy_plan_json_parses_with_empty_work_order() -> None:
    text = '{"goal": "g", "features": [{"title": "t", "files": ["a.py"]}]}'
    plan = _parse_structured_plan(text, project="Demo")
    item = plan.features[0]
    assert item.files == ["a.py"]
    assert item.symbols == []
    assert item.adds_symbols == []
    assert item.checks == []
    assert item.not_paths == []
    assert item.not_symbols == []


def test_work_order_list_fields_are_lenient() -> None:
    item = PlanItem(
        title="t",
        symbols="NetBalances",  # type: ignore[arg-type]
        adds_symbols=[" FormatMoney ", "", "SplitEqually"],
        not_paths="docs/tally.md",  # type: ignore[arg-type]
        not_symbols=None,  # type: ignore[arg-type]
    )
    assert item.symbols == ["NetBalances"]
    assert item.adds_symbols == ["FormatMoney", "SplitEqually"]
    assert item.not_paths == ["docs/tally.md"]
    assert item.not_symbols == []


def test_checks_parse_string_forms() -> None:
    item = PlanItem(
        title="t",
        checks=[  # type: ignore[arg-type]
            "exports FormatMoney",
            "test passes TestFormatMoney",
            "test_passes TestSplitEqually",
            "file contains tally.go FormatMoney",
            "base tests pass",
            "base_tests_pass",
        ],
    )
    assert item.checks == [
        WorkCheck(kind="exports", arg="FormatMoney"),
        WorkCheck(kind="test_passes", arg="TestFormatMoney"),
        WorkCheck(kind="test_passes", arg="TestSplitEqually"),
        WorkCheck(kind="file_contains", arg="tally.go", text="FormatMoney"),
        WorkCheck(kind="base_tests_pass"),
        WorkCheck(kind="base_tests_pass"),
    ]


def test_checks_file_contains_text_is_remainder_after_path() -> None:
    item = PlanItem(title="t", checks=["file contains docs/x.md hello world"])  # type: ignore[arg-type]
    assert item.checks == [WorkCheck(kind="file_contains", arg="docs/x.md", text="hello world")]


def test_checks_accept_structured_dicts() -> None:
    item = PlanItem(
        title="t",
        checks=[  # type: ignore[arg-type]
            {"kind": "exports", "arg": "FormatMoney"},
            {"kind": "file_contains", "arg": "tally.go", "text": "FormatMoney"},
            {"kind": "base_tests_pass"},
        ],
    )
    assert item.checks == [
        WorkCheck(kind="exports", arg="FormatMoney"),
        WorkCheck(kind="file_contains", arg="tally.go", text="FormatMoney"),
        WorkCheck(kind="base_tests_pass"),
    ]


def test_malformed_checks_are_dropped_not_fatal() -> None:
    item = PlanItem(
        title="t",
        checks=[  # type: ignore[arg-type]
            "the code works nicely",
            "exports",
            {"kind": "vibes", "arg": "FormatMoney"},
            {"kind": "exports"},
            42,
            None,
            "exports FormatMoney",
        ],
    )
    assert item.checks == [WorkCheck(kind="exports", arg="FormatMoney")]


def test_work_order_round_trips_through_plan_json() -> None:
    plan = StructuredSprintPlan(
        goal="g",
        features=[
            PlanItem(
                title="t",
                files=["tally.go"],
                symbols=["NetBalances"],
                adds_symbols=["FormatMoney"],
                checks=["exports FormatMoney"],  # type: ignore[arg-type]
                not_symbols=["NetBalances"],
            )
        ],
    )
    reloaded = StructuredSprintPlan.model_validate_json(plan.model_dump_json())
    item = reloaded.features[0]
    assert item.symbols == ["NetBalances"]
    assert item.adds_symbols == ["FormatMoney"]
    assert item.checks == [WorkCheck(kind="exports", arg="FormatMoney")]
    assert item.not_symbols == ["NetBalances"]


def test_render_markdown_shows_work_order() -> None:
    plan = StructuredSprintPlan(
        goal="g",
        features=[
            PlanItem(
                title="Add FormatMoney",
                files=["tally.go"],
                symbols=["NetBalances"],
                adds_symbols=["FormatMoney"],
                checks=[  # type: ignore[arg-type]
                    "exports FormatMoney",
                    "test passes TestFormatMoney",
                    "file contains tally.go FormatMoney",
                    "base tests pass",
                ],
                not_paths=["docs/tally.md"],
                not_symbols=["NetBalances"],
            )
        ],
    )
    md = plan.render_markdown()
    assert "_scope_: tally.go" in md
    assert "_relies on_: NetBalances" in md
    assert "_adds_: FormatMoney" in md
    assert "_done when (checked)_:" in md
    assert "exports FormatMoney" in md
    assert "test passes TestFormatMoney" in md
    assert "file contains tally.go: FormatMoney" in md
    assert "base tests pass" in md
    assert "_not_: docs/tally.md, NetBalances" in md


def test_render_markdown_omits_empty_work_order() -> None:
    plan = StructuredSprintPlan(goal="g", features=[PlanItem(title="plain")])
    md = plan.render_markdown()
    assert "_scope_" not in md
    assert "_relies on_" not in md
    assert "_done when (checked)_" not in md
    assert "_not_" not in md


def test_origin_round_trips_through_plan_json() -> None:
    text = (
        '{"goal": "g", "features": [{"title": "t", "origin": "instruction"}],'
        ' "bugs": [{"title": "b", "origin": "crew"}],'
        ' "ops": [{"title": "o"}]}'
    )
    plan = _parse_structured_plan(text, project="Demo")
    assert plan.features[0].origin == "instruction"
    assert plan.bugs[0].origin == "crew"
    assert plan.ops[0].origin is None
    dumped = plan.model_dump_json()
    assert '"origin":"instruction"' in dumped
    assert '"origin":"crew"' in dumped
