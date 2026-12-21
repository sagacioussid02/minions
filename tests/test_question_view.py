"""Question reference/view tests (PR 5 task 4, #550 revision model)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.service import (
    answer_question,
    guard_settled_questions,
    submit_question,
)
from minions.questions.store import QuestionStore
from minions.questions.view import (
    approval_currency_reason,
    parse_pr_reference,
    resolve_question_view,
)

PR_URL = "https://github.com/minionsy/ts-tally/pull/3"


def _question(**kw) -> QuestionRecord:
    base = {
        "project": "ts-tally",
        "asker_role": "engineer",
        "asker_agent_id": "engineer@ts-tally",
        "target_role": "operator",
        "question": "Should formatMoney round half-up?",
        "related_pr_url": PR_URL,
        "risk": "medium",
    }
    base.update(kw)
    return QuestionRecord(**base)


def _run_store(tmp_path: Path, pr_state: str | None) -> EngineerRunStore:
    store = EngineerRunStore(tmp_path / "runs.json")
    rec = EngineerRunRecord(
        decision_id="d1",
        project="ts-tally",
        completed_at=datetime.now(tz=UTC),
        pr_url=PR_URL,
        pr_number=3,
        pr_state=pr_state,
        pr_title="feat: add formatMoney helper",
    )
    store.update(rec)
    return store


def test_parse_pr_reference() -> None:
    assert parse_pr_reference(PR_URL) == ("minionsy/ts-tally", 3)
    assert parse_pr_reference("https://example.com/nope") is None
    assert parse_pr_reference(None) is None


def test_submit_freezes_filed_snapshot_and_reference(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "q.json")
    q = submit_question(_question(), store=store)
    assert q.related_pr_repo == "minionsy/ts-tally"
    assert q.related_pr_number == 3
    assert q.filed_snapshot is not None
    assert q.filed_snapshot["risk"] == "medium"
    assert q.filed_snapshot["related_pr_number"] == 3


def test_current_view_resolves_live_and_unavailable(tmp_path: Path) -> None:
    runs = _run_store(tmp_path, "open")
    q = _question()
    view = resolve_question_view(q, runs=runs)
    assert view.current["available"] is True
    assert view.current["pr"]["state"] == "open"
    assert view.current["pr"]["title"] == "feat: add formatMoney helper"

    empty = EngineerRunStore(tmp_path / "empty.json")
    view = resolve_question_view(q, runs=empty)
    assert view.current["available"] is False
    assert "no engineer-run record" in view.current["unavailable_reason"]


def test_changed_approval_time_fact_blocks_and_reasks(tmp_path: Path) -> None:
    qstore = QuestionStore(tmp_path / "q.json")
    q = submit_question(_question(), store=qstore)
    runs_open = _run_store(tmp_path, "open")
    answered = answer_question(
        q.id, store=qstore, answer="yes, half-up", answered_by="operator", runs=runs_open
    )
    assert answered.approval_revision is not None
    assert answered.approval_revision["pr_state"] == "open"
    # The approval revision is a snapshot: it does not move with the PR.
    runs_merged = _run_store(tmp_path / "r2", "merged")
    assert answered.approval_revision["pr_state"] == "open"

    reason = approval_currency_reason(answered, runs=runs_merged)
    assert reason is not None and "merged" in reason

    safe = guard_settled_questions([answered], store=qstore, runs=runs_merged)
    assert safe == []
    reasked = qstore.get(q.id)
    assert reasked is not None
    assert reasked.status is QuestionStatus.OPEN
    assert reasked.approval_stale_reason is not None
    assert reasked.approval_revision is None  # stale approval authorizes nothing


def test_unchanged_facts_pass_the_guard(tmp_path: Path) -> None:
    qstore = QuestionStore(tmp_path / "q.json")
    q = submit_question(_question(), store=qstore)
    runs = _run_store(tmp_path, "open")
    answered = answer_question(q.id, store=qstore, answer="yes", answered_by="operator", runs=runs)
    assert approval_currency_reason(answered, runs=runs) is None
    assert guard_settled_questions([answered], store=qstore, runs=runs) == [answered]
