"""engineer-loop task 4: merge requirements and the chain, assignment to merge."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.engineer.requirements import merge_requirements, shadow_would_block, waiting_on
from minions.github.models import PullRequest
from minions.runs.mirror import MirroredEngineerRunStore, task_run_id
from minions.runs.store import RunStore
from minions.scheduled.pr_review_loop import (
    StructuredReview,
    _default_review_builder,
    run_pr_review_loop,
)
from minions.settings.store import SettingsStore
from tests.test_engineer_loop import BROKEN, GOOD, GREEN, _VerifyGH
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _run_record, _save_record
from tests.test_settings_merge_paths import CREW, FOUNDER


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "on")


class _MovingGH(_VerifyGH):
    """A PR whose head moves when the engineer pushes a revision."""

    head = "a" * 40

    def get_pull_request(self, number: int) -> PullRequest:
        return super().get_pull_request(number).model_copy(update={"head_sha": self.head})


class _Builder:
    def __init__(self) -> None:
        self.qa_ok = False

    def __call__(self, *args: Any) -> StructuredReview:
        review = _default_review_builder(*args)
        if args[2].role == "qa_engineer" and not self.qa_ok:
            return review.model_copy(
                update={"verdict": "request_changes", "summary": "No test for the empty case."}
            )
        return review


def test_a_task_is_followed_from_assignment_to_merge(tmp_path: Path) -> None:
    runs_store = RunStore(tmp_path / "run_records.json")
    runs = MirroredEngineerRunStore(EngineerRunStore(tmp_path / "runs.json"), runs_store)
    decisions = DecisionStore(tmp_path / "decisions.json")
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    d = _decision()
    decisions.save(d)
    _save_record(runs, _run_record(str(d.id), pr_number=21))  # assigned: the task run opens
    gh, build = _MovingGH(GOOD, GREEN, body="Tests pass."), _Builder()

    def sweep() -> None:
        run_pr_review_loop(
            projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
            open_github_client=lambda _m: gh, settings_store=settings, review_builder=build,
        )  # fmt: skip

    sweep()  # reviewed: QA requests changes, so it does not merge
    rec = runs.get(str(d.id))
    assert rec is not None and gh.merge_calls == []
    qa = next(r for r in rec.reviewers if r.role == "qa_engineer")
    assert qa.status == "changes_requested" and qa.summary == "No test for the empty case."
    assert {r["name"]: r["met"] for r in rec.requirements}["qa"] is False
    assert rec.waiting_on == "QA Engineer requested changes"

    # revised: the engineer pushes a fix (as the follow-up sweep records it)
    gh.head, build.qa_ok = "b" * 40, True
    rec.reviewers, rec.review_status = [], "not_started"
    rec.last_followup_at = datetime.now(tz=UTC)
    runs.update(rec)

    sweep()  # re-reviewed, verified, merged
    rec = runs.get(str(d.id))
    assert rec is not None and gh.merge_calls == [21]
    assert all(r["met"] for r in rec.requirements) and rec.waiting_on is None

    tid = task_run_id(FOUNDER, str(d.id), None)
    steps = [(e.step, e.detail.get("text", "")) for e in runs_store.events(FOUNDER, tid)]
    names = [s for s, _ in steps]
    assert names[0] == "run"  # assigned
    for step in ("pr.opened", "review", "verification", "requirements", "merged"):
        assert step in names, step
    assert any("QA Engineer (qa_engineer@" in t and "request_changes" in t for _s, t in steps)
    assert sum(1 for s, t in steps if s == "verification") == 2  # one per pushed head
    assert names.index("pr.opened") < names.index("review") < names.index("merged")
    task = runs_store.get(FOUNDER, tid)
    assert task is not None and task.state == "succeeded"


def test_requirements_and_what_waits(tmp_path: Path) -> None:
    rec = _run_record("d1")
    reqs = merge_requirements(rec, head_sha="h", mode="on", permit=(False, "you merge high risk"))
    assert [r.name for r in reqs] == ["qa", "verification", "permission"]
    assert reqs[2].met is False and reqs[2].detail == "you merge high risk"
    assert waiting_on(reqs, held=False) == "QA is not assigned yet"
    assert waiting_on(reqs, held=True) == "an open question holds this PR"
    off = merge_requirements(rec, head_sha="h", mode="off")
    assert [r.name for r in off] == ["qa", "permission"]
    rec.verified_head_sha, rec.verification_ok = "h", False
    rec.verification_contradictions = ["`a.py` imports `x` from `b`, which `b.py` does not define"]
    assert (
        shadow_would_block(merge_requirements(rec, head_sha="h", mode="shadow")) or ""
    ).startswith("self-verification: ")


def test_a_contradicted_pr_waits_on_its_verification(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    d = _decision()
    decisions.save(d)
    _save_record(runs, _run_record(str(d.id), pr_number=21))
    gh = _VerifyGH(BROKEN, GREEN)
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, settings_store=settings,
    )  # fmt: skip
    rec = runs.get(str(d.id))
    assert rec is not None and gh.merge_calls == []
    assert (rec.waiting_on or "").startswith("self-verification: ")
