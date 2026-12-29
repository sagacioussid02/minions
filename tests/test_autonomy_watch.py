"""Post-merge CI watch and conflict handling (always-busy-crew task 8c)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy.conflicts import conflict_resolution_pending, decide, handle_conflicts
from minions.autonomy.postmerge import merges_to_check, watch_merges
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.decision import Decision, DecisionStatus, DecisionType

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
LOW_FILES = [{"filename": "src/app.py", "additions": 3, "deletions": 1, "patch": "+x"}]


def _merge_event(decision: str = "d1", *, age_h: float = 1, **extra: Any) -> ActivityEntry:
    return ActivityEntry(
        timestamp=NOW - timedelta(hours=age_h),
        event="autonomous_action",
        run_id=f"auto-{decision}",
        crew="autonomy",
        project="demo",
        decision_id=decision,
        agents=(),
        tenant_id="t1",
        extra={
            "action": "merge",
            "outcome": "merge",
            "shadow": False,
            "pr_number": 7,
            "pr_url": "https://example.test/pr/7",
            "head_sha": "abcdef1234567890",
            **extra,
        },
    )


class _GH:
    def __init__(
        self,
        *,
        merged: bool = True,
        ci: str | None = "failure",
        revert_error: bool = False,
        node_id: str | None = "N1",
    ) -> None:
        self.pr = SimpleNamespace(
            number=7, merged=merged, merge_commit_sha="m" * 40, node_id=node_id
        )
        self.ci = ci
        self.revert_error = revert_error
        self.reverts: list[dict[str, Any]] = []

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *a: object) -> None:
        return None

    def get_pull_request(self, n: int) -> Any:
        return self.pr

    def get_commit_check_status(self, sha: str) -> tuple[str | None, str | None]:
        return self.ci, "https://example.test/check"

    def open_draft_revert(self, **kw: Any) -> str:
        if self.revert_error:
            raise RuntimeError("boom")
        self.reverts.append(kw)
        return "https://example.test/pr/8"


def _watch(events: list[ActivityEntry], gh: _GH, *, notify_raises: bool = False) -> dict[str, Any]:
    log: list[ActivityEntry] = []
    frozen: list[tuple[str, str]] = []
    mails: list[str] = []
    failed: list[bool] = []

    def notify(subject: str, body: str) -> None:
        if notify_raises:
            raise RuntimeError("smtp down")
        mails.append(subject)

    counts = watch_merges(
        events=events,
        open_github=lambda _p: gh,
        record_activity=log.append,
        freeze=lambda p, r: frozen.append((p, r)),
        notify=notify,
        set_notify_failed=failed.append,
        now=NOW,
    )
    return {"counts": counts, "log": log, "frozen": frozen, "mails": mails, "failed": failed}


# ---- post-merge watch


def test_merges_to_check_skips_shadow_old_and_already_checked() -> None:
    done = _merge_event("d2")
    checked = ActivityEntry(
        timestamp=NOW, event="autonomous_action", run_id="x", crew="autonomy", project="demo",
        decision_id="d2", agents=(), tenant_id="t1",
        extra={"action": "post_merge_check", "outcome": "ci_green"},
    )  # fmt: skip
    events = [
        _merge_event("d1"),
        done,
        checked,
        _merge_event("d3", shadow=True),
        _merge_event("d4", age_h=30),
        _merge_event("d5", outcome="left_for_owner"),
    ]
    assert [e.decision_id for e in merges_to_check(events, NOW)] == ["d1"]


def test_green_ci_is_recorded_and_changes_nothing() -> None:
    r = _watch([_merge_event()], _GH(ci="success"))
    assert r["counts"]["green"] == 1
    assert r["frozen"] == [] and r["mails"] == []
    assert r["log"][0].extra["outcome"] == "ci_green"


def test_red_ci_freezes_opens_a_draft_revert_and_tells_the_owner() -> None:
    gh = _GH(ci="failure")
    r = _watch([_merge_event()], gh)
    assert r["counts"]["red"] == 1
    assert r["frozen"] and r["frozen"][0][0] == "demo"
    assert gh.reverts and gh.reverts[0]["pull_request_node_id"] == "N1"
    extra = r["log"][0].extra
    assert extra["outcome"] == "ci_red" and extra["frozen"] is True
    assert extra["revert_pr_url"] == "https://example.test/pr/8"
    assert len(r["mails"]) == 1 and "frozen" in r["mails"][0]


def test_a_failed_revert_still_freezes_and_says_so() -> None:
    r = _watch([_merge_event()], _GH(ci="failure", revert_error=True))
    assert r["frozen"]
    extra = r["log"][0].extra
    assert extra["revert_pr_url"] is None and "boom" in extra["revert_error"]
    assert "Press Revert" in extra["undo"]


def test_a_failed_owner_notice_marks_notifications_as_failing() -> None:
    r = _watch([_merge_event()], _GH(ci="failure"), notify_raises=True)
    assert r["frozen"] and r["failed"] == [True]


def test_running_ci_is_looked_at_again_not_recorded() -> None:
    r = _watch([_merge_event()], _GH(ci="pending"))
    assert r["counts"]["waiting"] == 1 and r["log"] == [] and r["frozen"] == []


def test_a_merge_with_no_ci_for_a_day_closes_as_unknown_without_freezing() -> None:
    r = _watch([_merge_event(age_h=23.999)], _GH(ci=None))
    assert r["counts"]["unknown"] == 1 and r["frozen"] == []
    assert r["log"][0].extra["outcome"] == "unknown"


def test_an_unmerged_pr_is_closed_as_unknown() -> None:
    r = _watch([_merge_event()], _GH(merged=False))
    assert r["counts"]["unknown"] == 1 and r["frozen"] == []


def test_an_unreadable_github_leaves_the_merge_to_the_next_pass() -> None:
    log: list[ActivityEntry] = []
    counts = watch_merges(
        events=[_merge_event()],
        open_github=lambda _p: None,
        record_activity=log.append,
        freeze=lambda p, r: None,
        notify=lambda s, b: None,
        set_notify_failed=lambda f: None,
        now=NOW,
    )
    assert counts["waiting"] == 1 and log == []


# ---- conflicts


def test_decide_low_risk_resolves_only_when_on_consented_and_unfrozen() -> None:
    ok = {"risk": "low", "mode": "on", "consent": "active", "frozen": False, "owner_commits": False}
    assert decide(**ok)[0] == "resolve"  # type: ignore[arg-type]
    assert decide(**{**ok, "mode": "shadow"})[0] == "would_resolve"  # type: ignore[arg-type]
    for bad in (
        {"mode": "off"},
        {"consent": "expired"},
        {"consent": None},
        {"frozen": True},
        {"frozen": None},
        {"owner_commits": True},
        {"owner_commits": None},
        {"risk": "medium"},
        {"risk": "high"},
    ):
        assert decide(**{**ok, **bad})[0] == "left_for_owner", bad  # type: ignore[arg-type]


class _CGH(_GH):
    def __init__(self, state: str = "dirty", files: list[dict[str, Any]] | None = None) -> None:
        super().__init__()
        self.state = state
        self.files = files if files is not None else LOW_FILES

    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(mergeable_state=self.state, head_sha="h1", head="br", base="main")

    def get_branch_ref(self, b: str) -> Any:
        return SimpleNamespace(sha="b1")

    def list_pull_request_files(self, n: int, per_page: int = 30) -> list[dict[str, Any]]:
        return self.files


def _rec() -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id="d1", project="demo", tenant_id="t1", completed_at=NOW,
        pr_number=7, pr_url="https://example.test/pr/7", branch_name="br", pr_state="open",
    )  # fmt: skip


def _conflicts(gh: _CGH, rec: EngineerRunRecord, **kw: Any) -> dict[str, Any]:
    queued: list[str] = []
    log: list[ActivityEntry] = []
    mails: list[str] = []
    saved: list[EngineerRunRecord] = []
    args: dict[str, Any] = {
        "tenant_id": "t1",
        "records": [rec],
        "open_github": lambda _p: gh,
        "mode": "on",
        "planner_risk": lambda _d: "low",
        "consent": lambda _p: "active",
        "frozen": lambda _p: False,
        "planned_files": lambda _r: ["src/app.py"],
        "operator_commits": lambda _g, _b: False,
        "queue_resolution": lambda r, risk: queued.append(r.decision_id),
        "save": saved.append,
        "record_activity": log.append,
        "notify": lambda s, b: mails.append(s),
        "set_notify_failed": lambda f: None,
        "now": lambda: NOW,
    }
    args.update(kw)
    counts = handle_conflicts(**args)
    return {"counts": counts, "queued": queued, "log": log, "mails": mails, "saved": saved}


def test_a_low_risk_conflict_is_queued_logged_as_attempt_and_told() -> None:
    rec = _rec()
    r = _conflicts(_CGH(), rec)
    assert r["queued"] == ["d1"] and r["counts"]["resolve_attempted"] == 1
    # Ledger-truth: queueing records the attempt, never the result — the
    # "resolve" row waits for a re-read that finds the PR clean.
    assert r["counts"]["resolve"] == 0
    extra = r["log"][0].extra
    assert extra["action"] == "conflict_resolution" and extra["outcome"] == "resolve_attempted"
    assert extra["attempt_key"] == "h1:b1"
    assert extra["shadow"] is False and extra["undo"]
    assert len(r["mails"]) == 1
    assert rec.conflict_blocked_key == "h1:b1"


def test_shadow_mode_only_records_what_it_would_do() -> None:
    r = _conflicts(_CGH(), _rec(), mode="shadow")
    assert r["queued"] == [] and r["mails"] == []
    assert r["log"][0].extra["outcome"] == "would_resolve" and r["log"][0].extra["shadow"] is True


def test_medium_risk_and_owner_commits_go_to_the_owner() -> None:
    two_dirs = [
        {"filename": "src/a/x.py", "additions": 1, "deletions": 0},
        {"filename": "src/b/y.py", "additions": 1, "deletions": 0},
    ]
    r = _conflicts(_CGH(files=two_dirs), _rec(), planned_files=lambda _r: ["src/"])
    assert r["queued"] == [] and r["counts"]["left_for_owner"] == 1
    r = _conflicts(_CGH(), _rec(), operator_commits=lambda _g, _b: True)
    assert r["queued"] == [] and r["counts"]["left_for_owner"] == 1


def test_a_change_outside_the_plan_or_on_a_protected_path_is_not_low() -> None:
    r = _conflicts(_CGH(), _rec(), planned_files=lambda _r: ["docs/other.py"])
    assert r["queued"] == []
    protected = [{"filename": ".github/workflows/ci.yml", "additions": 1, "deletions": 0}]
    r = _conflicts(_CGH(files=protected), _rec(), planned_files=lambda _r: [".github/"])
    assert r["queued"] == []


def test_a_clean_pr_and_an_already_seen_conflict_are_skipped() -> None:
    assert _conflicts(_CGH(state="clean"), _rec())["log"] == []
    rec = _rec()
    rec.conflict_blocked_key = "h1:b1"
    r = _conflicts(_CGH(), rec)
    assert r["log"] == [] and r["queued"] == []


def test_closed_dry_run_and_unreadable_prs_are_left_alone() -> None:
    closed = _rec()
    closed.pr_state = "merged"
    assert _conflicts(_CGH(), closed)["log"] == []
    r = _conflicts(_CGH(), _rec(), open_github=lambda _p: None)
    assert r["counts"]["errors"] == 1 and r["queued"] == []


def _conflict_decision(status: DecisionStatus) -> Decision:
    return Decision(
        project="demo",
        tenant_id="t1",
        type=DecisionType.BUG,
        summary="Resolve the merge conflict on PR #7",
        rationale="r",
        diff_or_plan="plan",
        risk="low",
        proposer_role="conflict_resolution",
        proposer_agent_id="conflict_resolution@demo",
        proposer_display_name="Conflict resolver",
        status=status,
        **{"existing_pr_number": 7, "existing_pr_branch": "br", "conflict_resolution": True},
    )


class _MovingGH(_CGH):
    def __init__(self) -> None:
        super().__init__()
        self.head_sha = "h1"

    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(
            mergeable_state=self.state, head_sha=self.head_sha, head="br", base="main"
        )


def _pending_from(filed: list[Decision]) -> Any:
    def pending(r: EngineerRunRecord) -> bool:
        return conflict_resolution_pending(filed, project=r.project, pr_number=r.pr_number)

    return pending


def test_a_pending_conflict_decision_blocks_a_duplicate() -> None:
    filed = [_conflict_decision(DecisionStatus.APPROVED)]
    r = _conflicts(_CGH(), _rec(), resolution_pending=_pending_from(filed))
    assert r["queued"] == [] and r["mails"] == []
    # A decision for another PR, or one already executed, does not block.
    other = _conflict_decision(DecisionStatus.APPROVED)
    other.__pydantic_extra__["existing_pr_number"] = 8  # type: ignore[index]
    assert not conflict_resolution_pending([other], project="demo", pr_number=7)
    done = _conflict_decision(DecisionStatus.EXECUTED)
    assert not conflict_resolution_pending([done], project="demo", pr_number=7)


def test_an_executed_conflict_decision_allows_a_requeue_once_the_head_moves() -> None:
    filed = [_conflict_decision(DecisionStatus.APPROVED)]
    pending = _pending_from(filed)
    gh = _MovingGH()
    rec = _rec()
    first = _conflicts(gh, rec, resolution_pending=pending)
    assert first["queued"] == []  # the filed decision is still unexecuted

    filed[0].status = DecisionStatus.EXECUTED
    gh.head_sha = "h2"  # the executed resolution pushed; the PR is still dirty
    second = _conflicts(gh, rec, resolution_pending=pending)
    assert second["queued"] == ["d1"] and second["counts"]["resolve_attempted"] == 1
    assert second["counts"]["resolve"] == 0


def test_a_failed_owner_notice_after_a_resolution_is_flagged() -> None:
    flags: list[bool] = []

    def boom(s: str, b: str) -> None:
        raise RuntimeError("down")

    r = _conflicts(_CGH(), _rec(), notify=boom, set_notify_failed=flags.append)
    assert r["queued"] == ["d1"] and flags == [True]
