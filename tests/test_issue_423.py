"""#423: blocked-work escalations must carry the diagnostic.

Covered here:
- a blocked run's diagnostic names the claim (id + text), the rejected
  path(s), and the preflight step's command + output, per project;
- a field the run did not record is stated as unavailable, explicitly;
- execute_approved outcomes are counted per project;
- the worker's blocked message is segmented per project and never
  refers to "the named claim";
- a question's text is frozen once notified to the owner — later
  blocked runs add context instead of rewriting it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from minions.crews.engineer import EngineerResult, _format_claims
from minions.models.decision import Decision, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.store import QuestionStore
from minions.scheduled.execute_approved import (
    ExecuteApprovedReport,
    ExecuteOutcome,
    _escalate_blocked_run,
    blocked_diagnostic,
)
from minions.scheduled.worker import JobBlockedError, make_execute_handler

A = UUID("aaaaaaaa-0000-0000-0000-000000000001")
T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def _decision(project: str = "go-tally") -> Decision:
    return Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary="Add the tally command",
        rationale="test",
        proposer_role="pm",
        proposer_agent_id="pm@go-tally",
    )


def _result(**kw: Any) -> EngineerResult:
    base: dict[str, Any] = {"decision_id": "d1", "skipped": True, "skip_reason": "blocked"}
    base.update(kw)
    return EngineerResult(**base)


def test_diagnostic_names_claim_path_step_command_and_output() -> None:
    result = _result(
        skip_reason="claim check failed twice; no PR opened",
        claim_violations=["`README.md` describes CI as running, but the repo has no CI workflow"],
        files_rejected=[".github/workflows/ci.yml"],
        preflight_attempted=True,
        preflight_ok=False,
        preflight_failure_step="typecheck",
        preflight_failure_command="go vet ./...",
        preflight_failure_tail="vet: ./tally.go:3: undefined: x",
    )
    diag = blocked_diagnostic(_decision(), None, result)
    assert "project: go-tally" in diag
    assert "[claim-1]" in diag
    assert "describes CI as running" in diag
    assert ".github/workflows/ci.yml" in diag
    assert "preflight step: typecheck" in diag
    assert "preflight command: go vet ./..." in diag
    assert "vet: ./tally.go:3: undefined: x" in diag
    assert "the named claim" not in diag


def test_diagnostic_says_unavailable_for_fields_the_run_did_not_record() -> None:
    diag = blocked_diagnostic(_decision(), None, _result())
    assert "claims: unavailable" in diag
    assert "rejected paths: unavailable" in diag
    assert "preflight: unavailable" in diag


def test_format_claims_assigns_stable_ids() -> None:
    assert _format_claims(["a", "b"]) == "[claim-1] a; [claim-2] b"


def test_engineer_result_carries_the_preflight_command() -> None:
    result = _result(preflight_failure_command="npm run typecheck")
    assert result.preflight_failure_command == "npm run typecheck"


def test_report_counts_are_per_project() -> None:
    report = ExecuteApprovedReport(
        started_at="t0",
        finished_at="t1",
        outcomes=[
            ExecuteOutcome(
                decision_id="1", project="hello-minions", status="skipped", blocked=True
            ),
            ExecuteOutcome(decision_id="2", project="go-tally", status="error"),
            ExecuteOutcome(decision_id="3", project="go-tally", status="executed"),
        ],
    )
    counts = report.counts_by_project()
    assert counts["hello-minions"] == {
        "executed": 0,
        "skipped": 1,
        "throttled": 0,
        "error": 0,
        "blocked": 1,
    }
    assert counts["go-tally"]["error"] == 1
    assert counts["go-tally"]["executed"] == 1
    assert report.blocked_count == 1


@contextmanager
def _lock(granted: bool) -> Iterator[bool]:
    yield granted


def _job() -> Any:
    from minions.jobs import Job, JobKind

    return Job(tenant_id=A, project=None, kind=JobKind.EXECUTE_APPROVED, run_at=T0)


def _blocked_outcome(project: str, reason: str) -> Any:
    return SimpleNamespace(
        status="skipped", project=project, reason=reason, blocked=True, diagnostic=None
    )


def test_worker_blocked_message_is_per_project_and_names_no_unnamed_claim() -> None:
    report = SimpleNamespace(
        outcomes=[
            _blocked_outcome(
                "hello-minions", "no allowed changes (.github/workflows/ci.yml rejected)"
            ),
            _blocked_outcome("go-tally", "preflight failed on step 'typecheck'"),
        ],
        executed=0,
        skipped=2,
        throttled=0,
    )
    handler = make_execute_handler(
        tenant_projects=lambda t: ["hello-minions", "go-tally"],
        execute=lambda projects: report,
        lock=lambda t: _lock(True),
    )
    with pytest.raises(JobBlockedError) as excinfo:
        handler(_job())
    message = str(excinfo.value)
    assert "the named claim" not in message
    hello, _, tally = message.partition(" | ")
    assert hello.startswith("engineer run blocked, no PR opened: hello-minions:")
    assert ".github/workflows/ci.yml" in hello
    assert tally.startswith("go-tally:")
    assert "typecheck" in tally
    assert "To unblock" in message


def test_worker_partial_blocked_summary_is_per_project() -> None:
    report = SimpleNamespace(
        outcomes=[
            SimpleNamespace(status="executed", project="hello-minions", reason=None, blocked=False),
            _blocked_outcome("go-tally", "preflight failed on step 'typecheck'"),
        ],
        executed=1,
        skipped=1,
        throttled=0,
    )
    handler = make_execute_handler(
        tenant_projects=lambda t: ["hello-minions", "go-tally"],
        execute=lambda projects: report,
        lock=lambda t: _lock(True),
    )
    out = handler(_job())
    assert out is not None
    assert out.startswith("executed 1, skipped 1, throttled 0, blocked 1 (go-tally: ")


def _guardrail_question(store: QuestionStore, decision: Decision) -> QuestionRecord:
    _escalate_blocked_run(store, decision, None, "first reason", diagnostic="first diagnostic")
    (q,) = store.list_by_status(QuestionStatus.ESCALATED)
    return q


def test_a_second_blocked_run_adds_context_without_rewriting_the_question(
    tmp_path: Path,
) -> None:
    store = QuestionStore(tmp_path / "q.json")
    decision = _decision()
    first = _guardrail_question(store, decision)
    assert "first diagnostic" in (first.context or "")

    _escalate_blocked_run(store, decision, None, "second reason", diagnostic="second diagnostic")

    questions = store.list_by_status(QuestionStatus.ESCALATED)
    assert len(questions) == 1
    q = questions[0]
    assert q.question == first.question
    assert "first diagnostic" in (q.context or "")
    assert "second diagnostic" in (q.context or "")


def test_question_store_freezes_the_text_once_the_owner_was_asked(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "q.json")
    q = QuestionRecord(
        project="Demo",
        asker_role="engineer",
        asker_agent_id="engineer@Demo",
        target_role="operator",
        question="Original wording the owner was emailed?",
        asked_at=T0,
        status=QuestionStatus.ASKED,
    )
    store.save(q)

    rewritten = q.model_copy(update={"question": "A shorter generic rewrite?"})
    store.save(rewritten)

    fetched = store.get(q.id)
    assert fetched is not None
    assert fetched.question == "Original wording the owner was emailed?"
    assert "A shorter generic rewrite?" in (fetched.context or "")


def test_question_store_allows_edits_before_any_notification(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "q.json")
    q = QuestionRecord(
        project="Demo",
        asker_role="engineer",
        asker_agent_id="engineer@Demo",
        target_role="manager",
        question="Draft wording?",
    )
    store.save(q)
    store.save(q.model_copy(update={"question": "Edited before anyone was asked?"}))
    fetched = store.get(q.id)
    assert fetched is not None
    assert fetched.question == "Edited before anyone was asked?"
