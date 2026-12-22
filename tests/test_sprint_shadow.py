"""Shadow comparison + backfill tests (PR 5 task 2, gate §7/§4.6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from minions.sprints.lifecycle import InMemorySprintStore, SprintLifecycle
from minions.sprints.shadow import (
    LegacySprintRow,
    backfill_sprints,
    compare_views,
    derive_legacy_view,
)
from minions.sprints.view import project_sprint_view

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _row(decision_id: str, number: int | None, status: str, days: int = 0) -> LegacySprintRow:
    return LegacySprintRow(
        decision_id=decision_id,
        sprint_number=number,
        status=status,
        created_at=T0 + timedelta(days=days),
    )


def test_backfill_preserves_numbers_and_states() -> None:
    lc = SprintLifecycle(InMemorySprintStore())
    rows = [
        _row("d0", 0, "executed", days=0),
        _row("d1", 1, "executed", days=7),
        _row("d2", 2, "rejected", days=14),
        _row("d3", 3, "approved", days=21),
    ]
    report = backfill_sprints(
        lc,
        tenant_id="t1",
        project_key="hello",
        rows=rows,
        dispatched_decision_ids={"d0", "d1"},
        completed_decision_ids={"d0", "d1"},
    )
    assert report.created == 4
    assert report.quarantined == []
    view = project_sprint_view(lc.store, tenant_id="t1", project_key="hello")
    states = {s.display_number: s.state for s in view.all_sprints}
    assert states == {
        0: "completed",
        1: "completed",
        2: "rejected",
        3: "approved_not_dispatched",
    }
    # Idempotent: a re-run creates nothing.
    again = backfill_sprints(
        lc,
        tenant_id="t1",
        project_key="hello",
        rows=rows,
        dispatched_decision_ids={"d0", "d1"},
        completed_decision_ids={"d0", "d1"},
    )
    assert again.created == 0 and again.skipped_existing == 4
    # And the next fresh draft allocates above the legacy maximum.
    nxt, _ = lc.create_draft(tenant_id="t1", project_key="hello", idempotency_key="fresh", plan={})
    assert nxt.display_number == 4


def test_backfill_duplicate_numbers_quarantined_earliest_keeps() -> None:
    """Gate §4.6: the tenant-less counter handed the same number to two
    sprints. Earliest keeps it; the later row is superseded with
    provenance, never silently merged."""
    lc = SprintLifecycle(InMemorySprintStore())
    rows = [
        _row("early", 5, "executed", days=0),
        _row("late", 5, "approved", days=3),
    ]
    report = backfill_sprints(
        lc,
        tenant_id="t1",
        project_key="p",
        rows=rows,
        dispatched_decision_ids={"early"},
        completed_decision_ids={"early"},
    )
    assert len(report.quarantined) == 1
    assert report.quarantined[0]["kept_decision_id"] == "early"
    view = project_sprint_view(lc.store, tenant_id="t1", project_key="p")
    by_decision = {s.decision_id: s for s in view.all_sprints}
    assert by_decision["early"].display_number == 5
    assert by_decision["early"].state == "completed"
    assert by_decision["late"].state == "superseded"
    assert by_decision["late"].display_number != 5


def test_backfill_unnumbered_rows_are_reported_not_invented() -> None:
    lc = SprintLifecycle(InMemorySprintStore())
    report = backfill_sprints(
        lc, tenant_id="t1", project_key="p", rows=[_row("dx", None, "pending")]
    )
    assert report.created == 0
    assert report.unnumbered == ["dx"]


def test_shadow_comparison_classifies_divergences() -> None:
    rows = [
        _row("d1", 1, "executed", days=0),
        _row("d2", 1, "pending", days=1),  # duplicate number (counter collision)
        _row("d3", None, "pending", days=2),  # unnumbered (bump failed)
    ]
    legacy = derive_legacy_view(rows, dispatched_decision_ids={"d1"})
    assert legacy.duplicate_numbers == [1]
    assert legacy.unnumbered == 1

    lc = SprintLifecycle(InMemorySprintStore())
    backfill_sprints(
        lc,
        tenant_id="t1",
        project_key="p",
        rows=rows,
        dispatched_decision_ids={"d1"},
        completed_decision_ids={"d1"},
    )
    view = project_sprint_view(lc.store, tenant_id="t1", project_key="p")
    divergences = compare_views(legacy, view)
    kinds = {(d.kind, d.field) for d in divergences}
    assert ("legacy-data-defect", "display_number") in kinds
    # Launch counts agree (1 executed) — no unexplained new-code-bug.
    assert not any(d.kind == "new-code-bug" for d in divergences)
