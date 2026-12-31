"""Sprint-close learning rows (delivery-floor-owner-feedback task 7, D8)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.crews.planning import _sprint_context_block
from minions.learning.capture import capture_ritual
from minions.learning.sprint_close import (
    apply_sprint_review_thumbs,
    blocked_reason_code,
    learning_note_for,
    learning_rows_for_project,
    write_sprint_close_learnings,
)
from minions.learning.store import AgentLearningStore
from minions.models.agile import AgileRitualRecord
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.learning import AgentLearningRecord
from minions.models.task import Task

T = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def _decision() -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project="go-tally", title="Sprint 2", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=2,
        tenant_id=T, proposer_role="manager", proposer_agent_id="manager@go-tally",
        created_at=NOW,
    )  # fmt: skip


def _task(d: Decision, title: str, **kw: Any) -> Task:
    base: dict[str, Any] = {
        "decision_id": d.id,
        "project": d.project,
        "category": "feature",
        "title": title,
        "description": "d",
        "owner_role": "engineer",
        "status": "done",
    }
    base.update(kw)
    return Task(**base)


def _store(tmp_path: Path) -> AgentLearningStore:
    return AgentLearningStore(tmp_path / "learning.json")


# --- close rows ---------------------------------------------------------------


def test_one_row_per_task_at_close_and_idempotent(tmp_path: Path) -> None:
    d = _decision()
    tasks = [
        _task(d, "Add export", pr_number=7),
        _task(
            d,
            "Fix totals",
            category="bug",
            status="blocked",
            payload={"blocked_reason_code": "guardrail_claims"},
        ),  # fmt: skip
        _task(d, "Write docs", category="docs", status="cancelled"),
    ]
    store = _store(tmp_path)
    saved = write_sprint_close_learnings(project="go-tally", tasks=tasks, store=store)
    assert len(saved) == 3
    rows = store.list_all()
    assert len(rows) == 3
    assert all(r.source_type == "sprint_close" for r in rows)
    assert {r.source_id for r in rows} == {str(t.id) for t in tasks}
    # writes always use the bare project key
    assert all(r.project == "go-tally" for r in rows)
    # a second close pass writes nothing twice
    assert write_sprint_close_learnings(project="go-tally", tasks=tasks, store=store) == []
    assert len(store.list_all(include_inactive=True)) == 3


def test_merged_and_blocked_fact_lines(tmp_path: Path) -> None:
    d = _decision()
    merged = _task(d, "Add export", pr_number=42)
    blocked = _task(
        d, "Fix totals", status="blocked", payload={"blocked_reason": "preflight_failed"}
    )
    prose = _task(
        d, "Spike", status="blocked", payload={"blocked_reason": "waiting on a human to look"}
    )
    stamped = _task(
        d, "Docs", status="blocked", payload={"last_dispatch_skip": {"code": "open_pr_cap"}}
    )
    store = _store(tmp_path)
    unrecorded = _task(d, "Add import", pr_number=43)
    write_sprint_close_learnings(
        project="go-tally",
        tasks=[merged, blocked, prose, stamped, unrecorded],
        store=store,
        pr_outcomes={str(merged.id): "merged"},
    )
    facts = {r.source_id: r.fact for r in store.list_all()}
    assert facts[str(merged.id)] == "go-tally order 'Add export' merged (PR #42)"
    # #826 r2: done is not a merge when the close record holds none.
    assert facts[str(unrecorded.id)] == (
        "go-tally order 'Add import' done, merge not recorded (PR #43)"
    )
    assert facts[str(blocked.id)] == "go-tally order 'Fix totals' blocked: preflight_failed"
    # prose is not a reason code: plain fallback
    assert facts[str(prose.id)] == "go-tally order 'Spike' blocked: blocked"
    assert facts[str(stamped.id)] == "go-tally order 'Docs' blocked: open_pr_cap"
    assert blocked_reason_code(merged) == "blocked"


def test_role_and_kind_from_task(tmp_path: Path) -> None:
    d = _decision()
    recorded = _task(d, "Arch", category="tech_debt", payload={"agent_role": "principal_engineer"})
    plain = _task(d, "Ship", owner_role="")
    store = _store(tmp_path)
    write_sprint_close_learnings(project="go-tally", tasks=[recorded, plain], store=store)
    by_id = {r.source_id: r for r in store.list_all()}
    assert by_id[str(recorded.id)].role == "principal_engineer"
    assert by_id[str(recorded.id)].agent_id == "principal_engineer@go-tally"
    assert by_id[str(recorded.id)].kind == "technical"
    # no recorded role and an empty owner role fall back to engineer
    assert by_id[str(plain.id)].role == "engineer"
    assert by_id[str(plain.id)].kind == "product"


# --- scrum stop -----------------------------------------------------------------


def _ritual(ritual: str) -> AgileRitualRecord:
    return AgileRitualRecord(
        project="go-tally", ritual=ritual, period_start=NOW - timedelta(hours=1),
        period_end=NOW, summary="standup notes", blockers=[], next_actions=["ship"],
    )  # fmt: skip


def test_scrum_ritual_captures_nothing_other_rituals_still_capture(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert capture_ritual(_ritual("scrum"), store) == []
    assert store.list_all(include_inactive=True) == []
    saved = capture_ritual(_ritual("sprint_planning"), store)
    assert len(saved) == 1 and saved[0].source_type == "agile_ritual"


# --- planner reads ---------------------------------------------------------------


def _row(
    project: str | None, fact: str, source_type: str, days_ago: int = 0
) -> AgentLearningRecord:
    return AgentLearningRecord(
        agent_id="engineer@x", role="engineer", project=project, kind="process",
        fact=fact, source_type=source_type, source_id=fact, confidence="medium",
        created_at=NOW - timedelta(days=days_ago),
    )  # fmt: skip


def test_planner_rows_match_both_keys_sprint_close_first(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save(_row("go-tally", "bare key ritual row", "agile_ritual"))
    store.save(_row(f"{T}:go-tally", "tenant key ritual row", "agile_ritual"))
    store.save(_row("go-tally", "bare key close row", "sprint_close"))
    store.save(_row(f"{T}:go-tally", "tenant key close row", "sprint_close"))
    store.save(_row("other", "unrelated project row", "sprint_close"))
    rows = learning_rows_for_project(store, project="go-tally", tenant_id=T)
    facts = [r.fact for r in rows]
    assert "unrelated project row" not in facts
    assert set(facts) == {
        "bare key ritual row",
        "tenant key ritual row",
        "bare key close row",
        "tenant key close row",
    }
    # sprint_close rows come first
    assert all(r.source_type == "sprint_close" for r in rows[:2])
    note = learning_note_for(store, T, "go-tally")
    block = _sprint_context_block(3, learning_note=note)
    assert "## Learning from past sprints" in block
    assert "tenant key close row" in block and "bare key close row" in block
    assert learning_note_for(None, T, "go-tally") == ""


# --- thumbs supersede -------------------------------------------------------------


def _review_question(task_id: str, thumb: str, **over: Any) -> Any:
    fields: dict[str, Any] = {
        "kind": "sprint_review",
        "status": "answered",
        "project": "go-tally",
        "approval_revision": {"thumbs": {task_id: thumb}, "look_into": "check totals"},
        "filed_snapshot": None,
        "model_extra": None,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def test_thumbs_supersede_replaces_row_and_is_idempotent(tmp_path: Path) -> None:
    d = _decision()
    liked = _task(d, "Add export", pr_number=7)
    disliked = _task(d, "Fix totals", pr_number=8)
    store = _store(tmp_path)
    write_sprint_close_learnings(project="go-tally", tasks=[liked, disliked], store=store)
    questions = [
        _review_question(str(liked.id), "up"),
        _review_question(str(disliked.id), "down"),
    ]
    saved = apply_sprint_review_thumbs(
        project="go-tally", questions=questions, tasks=[liked, disliked], store=store
    )
    assert len(saved) == 2
    active = {r.source_id: r for r in store.list_all()}
    assert "owner gave 'Add export' a thumbs up" in active[str(liked.id)].fact
    assert "owner gave 'Fix totals' a thumbs down" in active[str(disliked.id)].fact
    # the original close rows are superseded, not deleted
    all_rows = store.list_all(include_inactive=True)
    assert len(all_rows) == 4
    assert sum(1 for r in all_rows if r.superseded_by is not None) == 2
    # re-running with the same answers changes nothing
    assert (
        apply_sprint_review_thumbs(
            project="go-tally", questions=questions, tasks=[liked, disliked], store=store
        )
        == []
    )
    assert len(store.list_all(include_inactive=True)) == 4


def test_thumbs_noop_without_parsed_shape(tmp_path: Path) -> None:
    d = _decision()
    task = _task(d, "Add export", pr_number=7)
    store = _store(tmp_path)
    write_sprint_close_learnings(project="go-tally", tasks=[task], store=store)
    no_shape = _review_question(str(task.id), "down", approval_revision=None)
    unanswered = _review_question(str(task.id), "down", status="open")
    other_kind = _review_question(str(task.id), "down", kind="merge_pr")
    for questions in ([no_shape], [unanswered], [other_kind], []):
        assert (
            apply_sprint_review_thumbs(
                project="go-tally", questions=questions, tasks=[task], store=store
            )
            == []
        )
    rows = store.list_all(include_inactive=True)
    assert len(rows) == 1 and rows[0].superseded_by is None
