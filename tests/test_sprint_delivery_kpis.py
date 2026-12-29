from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from minions.sprint_delivery.kpis import Evidence, Merge, Plan, Scope, evaluate

START = datetime(2026, 12, 1, tzinfo=UTC)
END = START + timedelta(days=2)
SCOPE = Scope("tenant", "repo", "sprint", START, END, END + timedelta(days=3))
PLAN = Plan(
    "approved-1",
    SCOPE,
    (("f", "feature"), ("b1", "bug"), ("b2", "bug"), ("ops", "devops"), ("docs", "docs")),
    "checks",
    Decimal("5"),
    Decimal("3"),
    "at_most",
    Decimal("1"),
    timedelta(hours=6),
    Decimal("2"),
    timedelta(hours=48),
)


def merge(i):
    return Merge(
        i,
        i,
        END - timedelta(hours=1),
        "head",
        "dev",
        "head",
        "qa",
        "head",
        True,
        "head",
        True,
        END + timedelta(hours=2),
    )


FACTS = Evidence(
    scope=SCOPE,
    observed_method="checks",
    observed_baseline=Decimal("5"),
    observed_outcome=Decimal("3"),
    merges=tuple(merge(i) for i, _ in PLAN.work),
    merges_complete=True,
    unresolved_high_critical=False,
    next_eligible_at=END,
    next_drafts=(("draft", END + timedelta(hours=1)),),
    manual_kicks=0,
    continuity_complete=True,
    actual_spend=Decimal("2"),
    ledger_complete=True,
    attributed=True,
    duplicate_effects=0,
    applied_change="add an approval retry regression check",
    recurrence_checked=True,
    recurrence=False,
)


def status(plan=PLAN, ev=FACTS):
    return {k: v.status for k, v in evaluate(plan, ev).items()}


def test_all_kpis_have_separate_verified_evidence():
    assert set(status().values()) == {"met"}
    assert set(status(ev=Evidence(SCOPE)).values()) == {"unverified"}
    assert set(status(ev=replace(FACTS, scope=replace(SCOPE, tenant="wrong"))).values()) == {
        "unverified"
    }


def test_merge_replays_late_merges_and_conflicting_assignments():
    rows = FACTS.merges
    assert status(ev=replace(FACTS, merges=rows + rows))["delivery"] == "met"
    late = replace(rows[-1], merged_at=END)
    assert status(ev=replace(FACTS, merges=rows[:-1] + (late,)))["delivery"] == "missed"
    conflict = replace(rows[-1], pr_id=rows[0].pr_id)
    assert status(ev=replace(FACTS, merges=rows[:-1] + (conflict,)))["delivery"] == "unverified"


def test_review_run_and_acceptance_must_be_at_same_head_and_independent():
    for change in (
        {"review_head": "old"},
        {"checks_head": "old"},
        {"accepted_head": "old"},
        {"reviewer": "dev"},
    ):
        rows = (replace(FACTS.merges[0], **change), *FACTS.merges[1:])
        result = status(ev=replace(FACTS, merges=rows))
        assert result["quality"] == result["delivery"] == "missed"
    assert status(ev=replace(FACTS, unresolved_high_critical=True))["quality"] == "missed"
    assert status(ev=replace(FACTS, unresolved_high_critical=None))["quality"] == "unverified"


def test_unattributed_incomplete_or_duplicate_cost_never_passes():
    assert status(ev=replace(FACTS, attributed=False))["cost_reliability"] == "unverified"
    assert status(ev=replace(FACTS, ledger_complete=False))["cost_reliability"] == "unverified"
    assert status(ev=replace(FACTS, duplicate_effects=1))["cost_reliability"] == "missed"
    assert status(ev=replace(FACTS, actual_spend=Decimal("2.01")))["cost_reliability"] == "missed"


def test_checklist_exception_requires_a_reason_and_filler_does_not_count():
    rows = FACTS.merges[:-1]
    plan = replace(PLAN, delivery_ratio=Decimal("0.8"), exceptions=(("docs", "No docs delta"),))
    assert status(plan, replace(FACTS, merges=rows))["delivery"] == "met"
    assert (
        status(replace(plan, exceptions=(("docs", " "),)), replace(FACTS, merges=rows))["delivery"]
        == "missed"
    )
    filler = replace(FACTS.merges[-1], useful=False)
    assert status(plan, replace(FACTS, merges=rows + (filler,)))["delivery"] == "missed"


def test_continuity_outcome_and_learning_fail_independently():
    result = status(
        ev=replace(FACTS, manual_kicks=1, observed_outcome=Decimal("4"), recurrence=True)
    )
    assert result["continuity"] == result["outcome"] == result["learning"] == "missed"
    assert status(ev=replace(FACTS, observed_method="different"))["outcome"] == "unverified"
    assert status(ev=replace(FACTS, recurrence_checked=False))["learning"] == "unverified"
