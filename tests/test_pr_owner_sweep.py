"""Minimal smoke for the PR owner sweep — the pure helpers + dispatch path."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.notify.base import Notifier
from minions.questions.store import QuestionStore
from minions.scheduled.pr_owner_sweep import (
    _classify_failure,
    _is_owner_actionable,
    run_pr_owner_sweep,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class _SilentNotifier(Notifier):
    def notify_approval_request(self, decision: Decision) -> None: ...
    def notify_decision_resolved(self, decision: Decision) -> None: ...
    def notify_text(self, *, subject: str, body: str) -> None: ...


def _record(**kw: Any) -> EngineerRunRecord:
    defaults: dict[str, Any] = {
        "decision_id": _FIXED_DECISION_ID,
        "project": "Demo",
        "completed_at": datetime.now(tz=UTC),
        "pr_url": "https://x/p/1",
        "pr_number": 1,
        "branch_name": "minions/eng/x",
        "pr_state": "open",
        "owner_agent_id": "engineer@Demo#1",
    }
    defaults.update(kw)
    return EngineerRunRecord(**defaults)


_FIXED_DECISION_ID = "00000000-0000-4000-8000-000000000001"


def _decision() -> Decision:
    from uuid import UUID

    return Decision(
        id=UUID(_FIXED_DECISION_ID),
        project="Demo",
        type=DecisionType.FEATURE,
        summary="x",
        rationale="y",
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        status=DecisionStatus.EXECUTED,
    )


# --------------------------- pure helpers -----------------------------------


@pytest.mark.parametrize(
    ("ci", "merge", "expected"),
    [
        (None, "clean", None),
        ("success", "clean", None),
        ("failure", "clean", "ci_failure"),
        ("success", "dirty", "merge_conflict"),
        ("failure", "dirty", "merge_conflict"),  # conflict wins
    ],
)
def test_classify_failure(ci, merge, expected) -> None:
    assert _classify_failure(ci, merge) == expected


def test_is_owner_actionable_filters() -> None:
    assert _is_owner_actionable(_record())
    assert not _is_owner_actionable(_record(pr_state="merged"))
    assert not _is_owner_actionable(_record(pr_state="closed"))
    assert not _is_owner_actionable(_record(pr_number=None))
    assert not _is_owner_actionable(_record(branch_name=None))
    assert not _is_owner_actionable(_record(skipped=True))


# --------------------------- dispatch path ----------------------------------


class _FakeGH:
    def __init__(self, ci: str | None, merge: str | None) -> None:
        self.ci = ci
        self.merge = merge
        self.comments: list[str] = []

    def __enter__(self) -> _FakeGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pr_check_status(self, _n: int) -> tuple[str | None, str | None]:
        return self.ci, None

    def get_pr_merge_state(self, _n: int) -> str | None:
        return self.merge

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)


def _open_gh(ci: str | None, merge: str | None):
    gh = _FakeGH(ci, merge)
    return lambda _m: gh, gh


def test_healthy_pr_is_left_alone(tmp_path: Path) -> None:
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    questions = QuestionStore(tmp_path / "q.json")
    rec = _record()
    runs.update(rec)
    decisions.save(_decision())

    open_gh, gh = _open_gh(ci="success", merge="clean")
    runner_called = {"n": 0}

    def _runner(*a: Any, **k: Any) -> EngineerResult:
        runner_called["n"] += 1
        raise AssertionError("runner must not run for healthy PRs")

    report = run_pr_owner_sweep(
        projects_dir=REPO_ROOT / "projects",
        store=decisions,
        engineer_runs_store=runs,
        questions_store=questions,
        open_github_client=open_gh,
        notifier=_SilentNotifier(),
        dry_run=False,
        runner=_runner,
    )
    assert runner_called["n"] == 0
    assert len(report.outcomes) == 1
    assert report.outcomes[0].status == "healthy"


def test_failing_pr_redispatches_owner_in_place(tmp_path: Path) -> None:
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    questions = QuestionStore(tmp_path / "q.json")
    rec = _record(followup_attempts=0)
    runs.update(rec)
    decisions.save(_decision())

    open_gh, gh = _open_gh(ci="failure", merge="clean")
    captured: dict[str, Any] = {}

    def _runner(decision: Decision, manifest: Any, **kw: Any) -> EngineerResult:
        captured["target_branch"] = kw.get("target_branch")
        captured["existing_pr_number"] = kw.get("existing_pr_number")
        captured["retry_attempt"] = kw.get("retry_attempt")
        return EngineerResult(
            decision_id=_FIXED_DECISION_ID,
            pr_url=rec.pr_url,
            pr_number=1,
            dry_run=False,
        )

    report = run_pr_owner_sweep(
        projects_dir=REPO_ROOT / "projects",
        store=decisions,
        engineer_runs_store=runs,
        questions_store=questions,
        open_github_client=open_gh,
        notifier=_SilentNotifier(),
        api_key="k",
        dry_run=False,
        runner=_runner,
    )
    assert captured["target_branch"] == "minions/eng/x"
    assert captured["existing_pr_number"] == 1
    assert captured["retry_attempt"] == 1
    # Counter is on the SAME record — sticky.
    updated = runs.get(_FIXED_DECISION_ID)
    assert updated is not None
    assert updated.followup_attempts == 1
    assert report.outcomes[0].status == "retried"
    # Zero new Decisions filed by the sweep.
    assert len(decisions.list_all()) == 1


def test_at_cap_escalates_and_skips_thereafter(tmp_path: Path) -> None:
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    questions = QuestionStore(tmp_path / "q.json")
    # Already at the default cap (3) — next sweep should escalate, not retry.
    rec = _record(followup_attempts=3)
    runs.update(rec)
    decisions.save(_decision())

    open_gh, gh = _open_gh(ci="failure", merge="clean")

    def _runner(*a: Any, **k: Any) -> EngineerResult:
        raise AssertionError("runner must not run when at cap")

    report = run_pr_owner_sweep(
        projects_dir=REPO_ROOT / "projects",
        store=decisions,
        engineer_runs_store=runs,
        questions_store=questions,
        open_github_client=open_gh,
        notifier=_SilentNotifier(),
        dry_run=False,
        runner=_runner,
    )
    assert report.outcomes[0].status == "escalated"
    assert report.outcomes[0].question_id is not None
    # The record now has escalated_question_id set; next sweep must skip.
    updated = runs.get(_FIXED_DECISION_ID)
    assert updated is not None
    assert updated.escalated_question_id is not None
    # ONE Question Record created.
    assert len(questions.list_all()) == 1

    # Re-run — must produce a skipped outcome (no new Q, no retry).
    report2 = run_pr_owner_sweep(
        projects_dir=REPO_ROOT / "projects",
        store=decisions,
        engineer_runs_store=runs,
        questions_store=questions,
        open_github_client=open_gh,
        notifier=_SilentNotifier(),
        dry_run=False,
        runner=_runner,
    )
    assert report2.outcomes[0].status == "skipped"
    assert "awaiting operator" in (report2.outcomes[0].reason or "")
    assert report2.outcomes[0].reason_code == "awaiting_operator"
    assert len(questions.list_all()) == 1  # idempotent


# ----------------- bounded retries: skips burn budget (D4) -------------------


def _sweep(
    tmp_path: Path,
    runs: EngineerRunStore,
    decisions: DecisionStore,
    questions: QuestionStore,
    runner: Any,
) -> Any:
    open_gh, _gh = _open_gh(ci="failure", merge="clean")
    return run_pr_owner_sweep(
        projects_dir=REPO_ROOT / "projects",
        store=decisions,
        engineer_runs_store=runs,
        questions_store=questions,
        open_github_client=open_gh,
        notifier=_SilentNotifier(),
        api_key="k",
        dry_run=False,
        runner=runner,
    )


def _stores(tmp_path: Path) -> tuple[EngineerRunStore, DecisionStore, QuestionStore]:
    runs = EngineerRunStore(tmp_path / "runs.json")
    decisions = DecisionStore(tmp_path / "dec.json")
    questions = QuestionStore(tmp_path / "q.json")
    runs.update(_record(followup_attempts=0))
    decisions.save(_decision())
    return runs, decisions, questions


def _skip_runner(reason: str, code: str | None = None):
    def _runner(*a: Any, **k: Any) -> EngineerResult:
        return EngineerResult(
            decision_id=_FIXED_DECISION_ID,
            skipped=True,
            skip_reason=reason,
            skip_reason_code=code,
            dry_run=False,
        )

    return _runner


def test_grounding_refusal_escalates_at_the_cap(tmp_path: Path) -> None:
    """The RCA sequence: the same permanent refusal every sweep used to
    retry forever (#0/3, #1/3 forever). Now the third identical skip
    escalates and the PR goes quiet."""
    runs, decisions, questions = _stores(tmp_path)
    runner = _skip_runner("every proposed file exceeds the grounding limit")

    for _ in range(2):
        report = _sweep(tmp_path, runs, decisions, questions, runner)
        assert report.outcomes[0].status == "skipped"
        assert report.outcomes[0].reason_code == "engineer_skipped"
    assert len(questions.list_all()) == 0

    report = _sweep(tmp_path, runs, decisions, questions, runner)
    assert report.outcomes[0].status == "escalated"
    assert report.outcomes[0].reason_code == "engineer_skipped"
    assert len(questions.list_all()) == 1
    q = questions.list_all()[0]
    assert "grounding limit" in (q.context or "")
    assert "engineer_skipped" in (q.context or "")

    updated = runs.get(_FIXED_DECISION_ID)
    assert updated is not None
    assert updated.escalated_question_id is not None
    assert updated.consecutive_identical_skips == 3
    assert updated.followup_attempts == 0  # skips never counted as attempts

    # Next sweep: quiet, no second question.
    report = _sweep(tmp_path, runs, decisions, questions, runner)
    assert report.outcomes[0].status == "skipped"
    assert report.outcomes[0].reason_code == "awaiting_operator"
    assert len(questions.list_all()) == 1


def test_alternating_skip_reasons_escalate_at_the_total_ceiling(tmp_path: Path) -> None:
    runs, decisions, questions = _stores(tmp_path)
    codes = ["guardrail_claims", "preflight_failed"]
    state = {"i": 0}

    def runner(*a: Any, **k: Any) -> EngineerResult:
        code = codes[state["i"] % 2]
        state["i"] += 1
        return EngineerResult(
            decision_id=_FIXED_DECISION_ID,
            skipped=True,
            skip_reason=f"skip {code}",
            skip_reason_code=code,
            dry_run=False,
        )

    # Default episode total ceiling is 9 (flow_control): the 9th skip
    # escalates even though no code ever repeated consecutively.
    for _ in range(8):
        report = _sweep(tmp_path, runs, decisions, questions, runner)
        assert report.outcomes[0].status == "skipped"
    report = _sweep(tmp_path, runs, decisions, questions, runner)
    assert report.outcomes[0].status == "escalated"
    assert len(questions.list_all()) == 1
    q = questions.list_all()[0]
    assert "guardrail_claims" in (q.context or "")
    assert "preflight_failed" in (q.context or "")  # full reason history


def test_stale_episode_escalates_on_elapsed_time(tmp_path: Path) -> None:
    from datetime import timedelta

    runs, decisions, questions = _stores(tmp_path)
    rec = runs.get(_FIXED_DECISION_ID)
    assert rec is not None
    rec.skip_episode_first_at = datetime.now(tz=UTC) - timedelta(days=8)
    rec.skip_episode_total_attempts = 1
    runs.update(rec)

    report = _sweep(
        tmp_path, runs, decisions, questions, _skip_runner("preflight failed", "preflight_failed")
    )
    assert report.outcomes[0].status == "escalated"
    assert len(questions.list_all()) == 1
    assert "preflight_failed" in (questions.list_all()[0].context or "")


def test_second_identical_episode_does_not_double_escalate(tmp_path: Path) -> None:
    runs, decisions, questions = _stores(tmp_path)
    runner = _skip_runner("every proposed file exceeds the grounding limit")
    for _ in range(3):
        _sweep(tmp_path, runs, decisions, questions, runner)
    assert len(questions.list_all()) == 1

    # An external reset clears the escalation gate but not the episode:
    # the same code must not file a second question for this episode.
    rec = runs.get(_FIXED_DECISION_ID)
    assert rec is not None
    rec.escalated_question_id = None
    runs.update(rec)
    report = _sweep(tmp_path, runs, decisions, questions, runner)
    assert report.outcomes[0].status == "skipped"
    assert len(questions.list_all()) == 1


def test_a_real_attempt_resets_only_the_consecutive_counter(tmp_path: Path) -> None:
    runs, decisions, questions = _stores(tmp_path)
    skip = _skip_runner("claim check failed", "guardrail_claims")
    _sweep(tmp_path, runs, decisions, questions, skip)
    _sweep(tmp_path, runs, decisions, questions, skip)

    def worker(*a: Any, **k: Any) -> EngineerResult:
        return EngineerResult(decision_id=_FIXED_DECISION_ID, pr_url="https://x/p/1", dry_run=False)

    report = _sweep(tmp_path, runs, decisions, questions, worker)
    assert report.outcomes[0].status == "retried"
    rec = runs.get(_FIXED_DECISION_ID)
    assert rec is not None
    assert rec.followup_attempts == 1
    assert rec.consecutive_identical_skips == 0
    # Episode clocks survived the attempt.
    assert rec.skip_episode_total_attempts == 2
    assert rec.skip_episode_first_at is not None

    # Two more identical skips do not escalate (consecutive rebuilt)...
    _sweep(tmp_path, runs, decisions, questions, skip)
    report = _sweep(tmp_path, runs, decisions, questions, skip)
    assert report.outcomes[0].status == "skipped"
    # ...the third does, as a new episode.
    report = _sweep(tmp_path, runs, decisions, questions, skip)
    assert report.outcomes[0].status == "escalated"
    assert len(questions.list_all()) == 1
