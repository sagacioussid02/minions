from __future__ import annotations

from typing import Any

from minions.launch.report import (
    actions_billable_minutes,
    build_report,
    render_text,
    sprint_index,
)

DECISIONS = [
    {"id": "d1", "project": "p", "status": "approved", "sprint_number": 4},
    {"id": "d2", "project": "p", "status": "approved", "sprint_number": 5},
    {"id": "d3", "project": "p", "status": "rejected", "sprint_number": 6},
    {"id": "d4", "project": "p", "status": "approved", "sprint_number": 9},
    {"id": "d5", "project": "p", "status": "approved", "sprint_number": 10},
    {"id": "d6", "project": "p", "status": "approved", "sprint_number": None},
]


def _inputs(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "decisions": DECISIONS,
        "costs": [],
        "runs": [],
        "job_events": [],
        "items": [],
    }
    base.update(kw)
    return base


def test_sprint_index_ranks_distinct_non_rejected_numbers() -> None:
    idx = sprint_index(DECISIONS)
    assert idx == {"d1": 1, "d2": 2, "d4": 3, "d5": 4}  # d3 rejected, d6 no sprint


def test_spend_by_sprint_lane_role_and_unattributed() -> None:
    costs = [
        {"project": "p", "decision_id": "d1", "role": "engineer", "cost_usd": 1.0},
        {"project": "p", "decision_id": "d5", "role": "engineer", "cost_usd": 0.5},
        {"project": "p", "decision_id": "d6", "role": "planner", "cost_usd": 0.25},
        {"project": "p", "decision_id": "", "role": "chat", "cost_usd": 2.0},
    ]
    items = [
        {"project": "p", "decision_id": "d1", "kind": "bug", "source": "health", "state": "merged"}
    ]
    (r,) = build_report(**_inputs(costs=costs, items=items))
    assert r.spend_total == 3.75
    assert r.spend_by_sprint["sprint_1"] == 1.0
    assert r.spend_by_sprint["after_launch"] == 0.5
    assert r.spend_by_sprint["outside_sprint"] == 0.25
    assert r.spend_by_sprint["unattributed"] == 2.0
    assert r.spend_by_lane["incident"] == 1.0
    assert r.unattributed_usd == 2.0 and r.unattributed_rows == 1
    assert r.initiative == {"merged": 1}


def test_prs_cost_per_pr_and_retries() -> None:
    costs = [
        {"project": "p", "decision_id": "d1", "role": "engineer", "cost_usd": 0.6},
        {"project": "p", "decision_id": "", "role": "x", "cost_usd": 9.0},
    ]
    runs = [
        {"project": "p", "decision_id": "d1", "pr_url": "u1",
         "payload": {"merged_at": "t", "followup_attempts": 2, "review_round": 1}},
        {"project": "p", "decision_id": "d1", "pr_url": "u1", "payload": {}},
        {"project": "p", "decision_id": "d2", "pr_url": "u2", "payload": {"iteration_count": 3}},
        {"project": "p", "decision_id": "d2", "pr_url": None, "payload": {}},
    ]  # fmt: skip
    (r,) = build_report(**_inputs(costs=costs, runs=runs))
    assert (r.prs_opened, r.prs_merged) == (2, 1)
    assert r.cost_per_pr == 0.3  # unattributed $9 is not divided over PRs
    assert r.retries == {"followup_attempts": 2, "iteration_count": 3, "review_round": 1}


def test_job_events_sum_duration_and_actions_runs() -> None:
    ev = [
        {"project": "p", "event": "job_succeeded",
         "payload": {"duration_seconds": 30.5, "actions_run_id": "9"}},
        {"project": "p", "event": "job_retrying",
         "payload": {"duration_seconds": 10, "actions_run_id": "9"}},
        {"project": "p", "event": "job_dead", "payload": {}},
    ]  # fmt: skip
    (r,) = build_report(**_inputs(job_events=ev))
    assert r.jobs["events"] == 3 and r.jobs["measured"] == 2
    assert r.jobs["worker_seconds"] == 40.5 and r.jobs["actions_runs"] == 1


def test_render_states_sources_and_gaps() -> None:
    out = render_text(
        build_report(
            **_inputs(costs=[{"project": "p", "decision_id": "d1", "role": "r", "cost_usd": 1}])
        )
    )
    assert "n/a (no PRs)" in out
    assert "not available yet" in out and render_text([]) == "no launch data"


def test_billable_minutes_round_up() -> None:
    assert actions_billable_minutes(0, 1) == 1
    assert actions_billable_minutes(0, 61) == 2
