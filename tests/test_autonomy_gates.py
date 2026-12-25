"""Autonomy gates, risk floor, secret scan, ledger and the shadow pass."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import minions.autonomy.review as review_mod
from minions.activity import ActivityEntry
from minions.approval.store import DecisionStore
from minions.autonomy.gates import GateInputs, autonomy_mode, evaluate
from minions.autonomy.review import shadow_pass
from minions.autonomy.risk import risk_floor, scan_secrets
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    PRReviewerAssignment,
)
from minions.github.models import PullRequest
from minions.models.decision import Decision, DecisionType
from minions.scheduled.pr_review_loop import run_pr_review_loop

SRC = {"filename": "src/app.py", "additions": 5, "deletions": 1, "patch": "+x = 1"}
TEST = {"filename": "tests/test_app.py", "additions": 5, "deletions": 0, "patch": "+assert 1"}


def _inputs(**kw: Any) -> GateInputs:
    base: dict[str, Any] = {
        "mode": "shadow",
        "planner_risk": "low",
        "files": [SRC, TEST],
        "head_sha": "abc",
        "reviewed_head_sha": "abc",
        "reviewers_approved": True,
        "ci_conclusion": "success",
        "labels": [],
        "owner_must_merge": False,
        "budget_ok": True,
    }
    base.update(kw)
    return GateInputs(**base)


def _failed(**kw: Any) -> list[str]:
    return [g.name for g in evaluate(_inputs(**kw)).failed]


def test_all_gates_pass_is_would_merge_in_shadow_and_there_are_eleven() -> None:
    v = evaluate(_inputs())
    assert v.outcome == "would_merge" and v.failed == []
    assert len(v.gates) == 11


def test_mode_env() -> None:
    assert autonomy_mode({}) == "shadow"
    assert autonomy_mode({"MINIONS_AUTONOMY": "on"}) == "on"
    assert autonomy_mode({"MINIONS_AUTONOMY": "OFF"}) == "off"
    assert autonomy_mode({"MINIONS_AUTONOMY": "garbage"}) == "shadow"


def test_off_and_on_never_report_would_merge() -> None:
    assert evaluate(_inputs(mode="off")).outcome == "left_for_owner"
    # `on` is not buildable yet: deferred gates (consent, notifier) block it.
    assert evaluate(_inputs(mode="on")).outcome == "left_for_owner"


def test_protected_path_forces_high_and_names_the_path() -> None:
    mig = {"filename": "db/migrations/0001.sql", "additions": 1, "deletions": 0, "patch": "+x"}
    v = evaluate(_inputs(files=[SRC, mig]))
    assert v.outcome == "left_for_owner" and v.effective_risk == "high"
    assert "protected_paths" in [g.name for g in v.failed]
    assert (
        "db/migrations/0001.sql" in next(g for g in v.gates if g.name == "protected_paths").detail
    )


def test_floor_never_lowers_planner_high() -> None:
    v = evaluate(_inputs(planner_risk="high"))
    assert v.effective_risk == "high" and "risk" in [g.name for g in v.failed]


def test_floor_levels() -> None:
    assert risk_floor([TEST])[0] == "low"
    other = {"filename": "lib/b.py", "additions": 1, "deletions": 0, "patch": "+y"}
    assert risk_floor([SRC, other])[0] == "medium"
    many = [dict(SRC, filename=f"src/f{i}.py") for i in range(26)]
    assert risk_floor(many)[0] == "high"
    big = dict(SRC, additions=900)
    assert risk_floor([big])[0] == "high"
    assert risk_floor([SRC], scope_mismatch=True)[0] == "high"


def test_secret_scan_names_class_not_value() -> None:
    leak = dict(SRC, patch='+key = "AKIAABCDEFGHIJKLMNOP"')
    classes, _ = scan_secrets([leak])
    assert classes == ["aws_access_key"]
    v = evaluate(_inputs(files=[leak]))
    detail = next(g for g in v.gates if g.name == "secret_scan").detail
    assert detail == "aws_access_key" and "AKIA" not in detail
    assert "secret_scan" in [g.name for g in v.failed]


def test_secret_scan_ignores_removed_lines_and_fails_on_missing_patch() -> None:
    assert scan_secrets([dict(SRC, patch='-k = "AKIAABCDEFGHIJKLMNOP"')])[0] == []
    classes, why = scan_secrets([dict(SRC, patch=None)])
    assert classes is None and why
    assert "secret_scan" in _failed(files=[dict(SRC, patch=None)])


def test_approval_on_an_old_sha_does_not_count() -> None:
    assert "reviewers_on_sha" in _failed(head_sha="new", reviewed_head_sha="old")
    assert "reviewers_on_sha" in _failed(reviewed_head_sha=None)


def test_unreadable_gates_fail() -> None:
    assert "risk" in _failed(files=None)
    assert "ci" in _failed(ci_conclusion=None)
    assert "owner_hold" in _failed(labels=None)
    assert "freeze" in _failed(freeze_active=None)
    assert "reviewers_on_sha" in _failed(reviewers_approved=None)


def test_ci_failure_hold_label_owner_must_merge_and_freeze() -> None:
    assert "ci" in _failed(ci_conclusion="failure")
    assert "owner_hold" in _failed(labels=["minions:needs-approval"])
    assert "owner_hold" in _failed(owner_must_merge=True)
    assert "freeze" in _failed(freeze_active=True)


def test_shadow_pass_records_would_merge_once_and_never_merges() -> None:
    rec = EngineerRunRecord(
        decision_id="d1",
        project="Demo",
        completed_at=datetime.now(tz=UTC),
        pr_url="https://github.com/x/Demo/pull/7",
        pr_number=7,
        pr_state="open",
        review_status="crew_approved",
        reviewed_head_sha="abc",
        reviewers=[
            PRReviewerAssignment(role="ttl", agent_id="a", display_name="A", status="approved")
        ],
    )

    class GH:
        merges = 0

        def __enter__(self) -> GH:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def get_pull_request(self, n: int) -> PullRequest:
            return PullRequest(
                number=n, title="t", state="open", head="b", head_sha="abc",
                base="main", draft=False, html_url="u", labels=[],
            )  # fmt: skip

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [SRC, TEST]

        def get_pr_check_status(self, n: int) -> tuple[str, None]:
            return "success", None

        def merge_pull_request(self, **_: Any) -> bool:
            GH.merges += 1
            return True

    events: list[ActivityEntry] = []
    saved: list[EngineerRunRecord] = []
    kw: dict[str, Any] = {
        "tenant_id": "t1",
        "records": [rec],
        "open_github": lambda _p: GH(),
        "planner_risk": lambda _d: "low",
        "save": saved.append,
        "record_activity": events.append,
        "mode": "shadow",
        "budget_ok": lambda _p: True,
    }
    r1 = shadow_pass(**kw)
    r2 = shadow_pass(**kw)  # unchanged PR: no second ledger entry
    assert (r1.would_merge, r2.would_merge) == (1, 1)
    assert len(events) == 1 and GH.merges == 0
    e = events[0]
    assert e.event == "autonomous_action" and e.extra is not None
    assert e.extra["outcome"] == "would_merge" and e.extra["shadow"] is True
    assert len(e.extra["gates"]) == 11


def test_the_shadow_module_has_no_merge_call() -> None:
    assert "merge_pull_request" not in inspect.getsource(review_mod)


class _LoopGH:
    def __init__(self, sha: str) -> None:
        self.sha = sha
        self.merges = 0

    def __enter__(self) -> _LoopGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pr_merge_state(self, n: int) -> str:
        return "clean"

    def get_pull_request(self, n: int) -> PullRequest:
        return PullRequest(
            number=n, title="t", state="open", head="b", head_sha=self.sha,
            base="main", draft=False, html_url="u",
        )  # fmt: skip

    def get_pr_check_status(self, n: int) -> tuple[str, str]:
        return "success", "https://ci/7"

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        return None

    def merge_pull_request(self, **_: Any) -> bool:
        self.merges += 1
        return True


def _loop_setup(tmp_path: Path) -> tuple[DecisionStore, EngineerRunStore, Decision]:
    decisions = DecisionStore(tmp_path / "d.json")
    d = Decision(
        project="Demo", type=DecisionType.FEATURE, summary="s", rationale="r",
        diff_or_plan="p", proposer_role="manager", proposer_agent_id="m@Demo", risk="low",
    )  # fmt: skip
    decisions.save(d)
    runs = EngineerRunStore(tmp_path / "r.json")
    from minions.crews.engineer import EngineerResult

    runs.save(
        EngineerResult(
            decision_id=str(d.id), pr_url="https://github.com/x/Demo/pull/7", pr_number=7,
            branch_name="b", files_changed=["src/a.py", "tests/test_a.py"], dry_run=False,
        ),
        project="Demo",
    )  # fmt: skip
    return decisions, runs, d


PROJECTS = Path(__file__).resolve().parents[1] / "projects"


def test_review_loop_with_allow_merge_false_reviews_pins_sha_and_never_merges(
    tmp_path: Path,
) -> None:
    decisions, runs, d = _loop_setup(tmp_path)
    gh = _LoopGH("sha1")
    run_pr_review_loop(
        projects_dir=PROJECTS, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, allow_merge=False,
    )  # fmt: skip
    rec = runs.get(str(d.id))
    assert rec is not None
    assert rec.review_status == "crew_approved" and rec.reviewed_head_sha == "sha1"
    assert gh.merges == 0 and rec.merge_attempted_at is None


def test_branch_moving_after_approval_triggers_a_fresh_review(tmp_path: Path) -> None:
    decisions, runs, d = _loop_setup(tmp_path)
    run_pr_review_loop(
        projects_dir=PROJECTS, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: _LoopGH("sha1"), allow_merge=False,
    )  # fmt: skip
    gh2 = _LoopGH("sha2")
    run_pr_review_loop(
        projects_dir=PROJECTS, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh2, allow_merge=False,
    )  # fmt: skip
    rec = runs.get(str(d.id))
    assert rec is not None and rec.reviewed_head_sha == "sha2"
    assert rec.review_status == "crew_approved"


def test_github_changes_requested_holds_the_merge() -> None:
    # ts-tally #3 (Dec 25): a person asked for changes on GitHub, the crew
    # had approved the head, and the gates would have let it merge.
    assert _failed(changes_requested=True) == ["owner_hold"]
    v = evaluate(_inputs(changes_requested=True))
    assert "changes requested on GitHub" in [g.detail for g in v.gates if g.name == "owner_hold"]


def test_a_live_question_on_the_pr_holds_the_merge() -> None:
    assert _failed(held_by_question=True) == ["owner_hold"]


def test_unread_reviews_or_questions_fail_closed() -> None:
    assert _failed(changes_requested=None) == ["owner_hold"]
    assert _failed(held_by_question=None) == ["owner_hold"]
