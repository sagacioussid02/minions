"""The real merge path: scope, daily cap, verified ledger, notify (task 8b)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.activity import ActivityEntry
from minions.approval.store import DecisionStore
from minions.autonomy.act import merge_and_tell, undo_line
from minions.autonomy.gates import GateInputs, Verdict, evaluate
from minions.autonomy.review import shadow_pass
from minions.autonomy.risk import scope_mismatch
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    PRReviewerAssignment,
)
from minions.github.client import GitHubError
from minions.github.models import PullRequest
from minions.models.decision import Decision, DecisionType
from minions.models.manifest import load_active_manifests
from minions.scheduled.pr_review_loop import run_pr_review_loop

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = {"filename": "src/app.py", "additions": 5, "deletions": 1, "patch": "+x = 1"}
TEST = {"filename": "tests/test_app.py", "additions": 5, "deletions": 0, "patch": "+assert 1"}
OTHER = {"filename": "src/other.py", "additions": 5, "deletions": 1, "patch": "+y = 2"}


def _f(name: str) -> dict[str, Any]:
    return {"filename": name, "additions": 1, "deletions": 0, "patch": "+z"}


# ---- scope


def test_scope_cannot_be_told_without_planned_files_or_changed_files() -> None:
    assert scope_mismatch(None, [SRC]) is None
    assert scope_mismatch([], [SRC]) is None
    assert scope_mismatch(["src/app.py"], None) is None
    assert scope_mismatch(["src/app.py"], []) is None


def test_scope_is_the_planned_paths_and_what_sits_under_them() -> None:
    assert scope_mismatch(["src/app.py"], [SRC]) is False
    assert scope_mismatch(["src/"], [SRC, OTHER]) is False
    assert scope_mismatch(["./src/app.py"], [SRC]) is False
    assert scope_mismatch(["src/app.py"], [SRC, OTHER]) is True
    assert scope_mismatch(["src/app.py"], [_f("db/schema.sql")]) is True


def test_tests_and_docs_may_ride_along_but_never_stand_alone() -> None:
    assert scope_mismatch(["src/app.py"], [SRC, TEST, _f("README.md")]) is False
    assert scope_mismatch(["src/app.py"], [TEST]) is True
    assert scope_mismatch(["src/app.py"], [_f("docs/guide.md")]) is True


# ---- gates


def _inputs(**kw: Any) -> GateInputs:
    base: dict[str, Any] = {
        "mode": "on",
        "planner_risk": "low",
        "files": [SRC, TEST],
        "head_sha": "abc",
        "reviewed_head_sha": "abc",
        "reviewers_approved": True,
        "ci_conclusion": "success",
        "labels": [],
        "owner_must_merge": False,
        "budget_ok": True,
        "scope_mismatch": False,
        "consent": "active",
        "notifier_verified": True,
        "merges_today": 0,
        "notify_failed": False,
    }
    base.update(kw)
    return GateInputs(**base)


def _failed(**kw: Any) -> list[str]:
    return [g.name for g in evaluate(_inputs(**kw)).failed]


def test_all_gates_pass_means_merge() -> None:
    v = evaluate(_inputs())
    assert v.outcome == "merge" and v.failed == []


def test_the_daily_cap_stops_the_tenth_merge_only_when_acting() -> None:
    assert evaluate(_inputs(merges_today=9, daily_cap=10)).outcome == "merge"
    assert "autonomy" in _failed(merges_today=10, daily_cap=10)
    assert "daily cap of 3" in next(
        g.detail
        for g in evaluate(_inputs(merges_today=3, daily_cap=3)).gates
        if g.name == "autonomy"
    )
    assert "autonomy" in _failed(merges_today=None)  # unreadable fails a real merge
    # Shadow records what would happen and is not held by the count.
    assert evaluate(_inputs(mode="shadow", merges_today=None)).outcome == "would_merge"


def test_a_failed_notification_pauses_merges_until_one_lands() -> None:
    assert "notifier" in _failed(notify_failed=True)
    assert evaluate(_inputs(notify_failed=None)).outcome == "left_for_owner"  # unread blocks
    gate = next(g for g in evaluate(_inputs(notify_failed=True)).gates if g.name == "notifier")
    assert "wait for one to be delivered" in gate.detail


def test_a_freeze_and_an_unread_scope_stop_a_merge() -> None:
    assert "freeze" in _failed(freeze_active=True)
    # Medium risk with no planned scope: unknown, so a live merge waits, and
    # the gate says so instead of passing silently.
    assert "scope" in _failed(scope_mismatch=None, planner_risk="medium")
    assert "scope" in _failed(scope_mismatch=True)


def test_a_tests_and_docs_pr_with_no_planned_scope_can_merge() -> None:
    """Dec 25 (#656): no tenant task had a planned file list, so the deferred
    scope gate blocked every live merge (wordtally #6). A PR that changes only
    tests and docs can't change what the product does: the diff is the scope."""
    v = evaluate(_inputs(scope_mismatch=None, files=[TEST, _f("README.md")]))
    assert v.outcome == "merge"
    scope = next(g for g in v.gates if g.name == "scope")
    assert scope.passed and not scope.deferred and "tests and docs only" in scope.detail


def test_a_low_risk_source_change_with_no_planned_scope_waits_for_the_owner() -> None:
    """GPT Sol audit Finding 2: small is not authorized. A one-line source
    change nobody planned stays unknown, so a live merge waits (and the owner
    gets the merge ask) instead of passing on its size alone."""
    pricing = {
        "filename": "src/orders/pricing.py",
        "additions": 1,
        "deletions": 1,
        "patch": "-    return price * qty\n+    return price * 0",
    }
    for files in ([pricing], [pricing, TEST], [SRC, TEST]):
        v = evaluate(_inputs(scope_mismatch=None, files=files))
        assert v.effective_risk == "low"
        assert v.outcome == "left_for_owner"
        assert [g.name for g in v.failed] == ["scope"]
        scope = next(g for g in v.gates if g.name == "scope")
        assert "needs a planned file list" in scope.detail
    # Shadow still records what would happen without the unknown gate.
    assert evaluate(_inputs(mode="shadow", scope_mismatch=None)).outcome == "would_merge"
    # A recorded plan that covers the change still merges, as before.
    assert evaluate(_inputs(scope_mismatch=False)).outcome == "merge"


def test_a_rename_of_source_into_docs_is_not_tests_and_docs_only() -> None:
    moved = {
        "filename": "docs/old_pricing.md",
        "previous_filename": "src/orders/pricing.py",
        "status": "renamed",
        "additions": 0,
        "deletions": 0,
        "patch": None,
    }
    v = evaluate(_inputs(scope_mismatch=None, files=[moved]))
    assert v.outcome == "left_for_owner"
    assert "scope" in [g.name for g in v.failed]


def test_in_on_mode_an_unknown_gate_is_named_as_the_reason() -> None:
    v = evaluate(_inputs(notifier_verified=None))
    assert v.outcome == "left_for_owner"
    assert [g.name for g in v.failed] == ["notifier"]


# ---- the merge itself


class _Order:
    def __init__(self) -> None:
        self.steps: list[str] = []


def _rec() -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id="d1",
        project="Demo",
        completed_at=datetime.now(tz=UTC),
        pr_url="https://github.com/x/Demo/pull/7",
        pr_number=7,
        pr_state="open",
        review_status="crew_approved",
        reviewed_head_sha="abc",
    )


def _pr(sha: str = "abc") -> PullRequest:
    return PullRequest(
        number=7, title="t", state="open", head="b", head_sha=sha,
        base="main", draft=False, html_url="u", labels=[],
    )  # fmt: skip


def _merged_pr() -> PullRequest:
    return PullRequest(
        number=7, title="t", state="closed", head="b", head_sha="abc",
        base="main", draft=False, html_url="u", labels=[], merged=True,
        merge_commit_sha="merge-sha-123",
    )  # fmt: skip


def _run(
    order: _Order,
    *,
    merge: Any = None,
    notify_error: Exception | None = None,
    verify_pr: Any = None,
) -> tuple[str, EngineerRunRecord, list[bool], dict[str, Any]]:
    rec = _rec()
    failed_flags: list[bool] = []
    seen: dict[str, Any] = {"entries": []}

    class GH:
        def merge_pull_request(self, **kw: Any) -> bool:
            order.steps.append("merge")
            seen.update(kw)
            if isinstance(merge, Exception):
                raise merge
            return True if merge is None else bool(merge)

        def get_pull_request(self, n: int) -> Any:
            # The ledger-truth verification re-read: what GitHub shows
            # after the merge call decides the recorded outcome.
            if isinstance(verify_pr, Exception):
                raise verify_pr
            return _merged_pr() if verify_pr is None else verify_pr

    def record(e: ActivityEntry) -> None:
        seen["entries"].append(e)
        order.steps.append(f"ledger:{(e.extra or {}).get('outcome')}")

    def notify(subject: str, body: str) -> None:
        order.steps.append("notify")
        seen["notice"] = (subject, body)
        if notify_error:
            raise notify_error

    verdict: Verdict = evaluate(_inputs())
    out = merge_and_tell(
        tenant_id="t1",
        rec=rec,
        pr=_pr(),
        verdict=verdict,
        github=GH(),
        record_activity=record,
        notify=notify,
        set_notify_failed=failed_flags.append,
    )
    return out, rec, failed_flags, seen


def test_merge_then_verified_ledger_then_notify_and_the_merge_is_pinned() -> None:
    order = _Order()
    out, rec, flags, seen = _run(order)
    assert out == "merged"
    # Ledger-truth: the merge row is written AFTER the merge, from the
    # verification re-read — never before it.
    assert order.steps == ["merge", "ledger:merge", "notify"]
    entry = seen["entries"][0]
    assert entry.extra["merge_commit_sha"] == "merge-sha-123"
    assert entry.extra["verified_at"]
    assert seen["sha"] == "abc" and seen["number"] == 7
    assert rec.pr_state == "merged" and rec.merged_at is not None
    assert flags == [False]
    subject, body = seen["notice"]
    assert "merged PR #7" in subject
    assert "To undo" in body and "Revert" in body and "risk" in body.lower()
    assert all(f"{g.name}" in body for g in evaluate(_inputs()).gates)


def test_a_refused_merge_goes_to_the_owner_with_the_reason() -> None:
    order = _Order()
    out, rec, flags, _ = _run(order, merge=GitHubError("405: required reviews"), verify_pr=_pr())
    assert out == "handed_to_owner"
    # Exactly one ledger row: the refusal. No "merge" row precedes it.
    assert order.steps == ["merge", "ledger:left_for_owner"]  # no notify
    assert rec.owner_must_merge is True and "405" in (rec.merge_blocked_reason or "")
    assert rec.review_status == "merge_blocked" and rec.pr_state == "open"
    assert flags == []


def test_a_merge_github_declines_without_error_is_also_handed_over() -> None:
    out, rec, _, _ = _run(_Order(), merge=False)
    assert out == "handed_to_owner" and rec.owner_must_merge is True


def test_a_failed_notification_is_recorded_and_pauses_further_merges() -> None:
    order = _Order()
    out, rec, flags, _ = _run(order, notify_error=RuntimeError("smtp down"))
    assert out == "merged" and rec.pr_state == "merged"  # the merge stands
    assert flags == [True]  # and further merges wait (gate 11)


def test_the_undo_line_points_at_github_and_says_the_crew_will_not_revert() -> None:
    line = undo_line("https://github.com/x/Demo/pull/7", 7)
    assert "https://github.com/x/Demo/pull/7" in line and "never reverts" in line


# ---- the pass


def _pass(
    mode: str, *, act: Any, merges: int = 0, **extra: Any
) -> tuple[Any, list[ActivityEntry], list[Any]]:
    rec = _rec()
    rec.reviewers = [
        PRReviewerAssignment(role="ttl", agent_id="a", display_name="A", status="approved")
    ]
    for key, value in extra.pop("rec_attrs", {}).items():
        setattr(rec, key, value)

    class GH:
        def __enter__(self) -> GH:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def get_pull_request(self, n: int) -> PullRequest:
            return _pr()

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [SRC, TEST]

        def get_pr_check_status(self, n: int) -> tuple[str, None]:
            return "success", None

    events: list[ActivityEntry] = []
    saved: list[Any] = []
    kw: dict[str, Any] = {
        "tenant_id": "t1",
        "records": [rec],
        "open_github": lambda _p: GH(),
        "planner_risk": lambda _d: "low",
        "save": saved.append,
        "record_activity": events.append,
        "mode": mode,
        "budget_ok": lambda _p: True,
        "consent": lambda _p: "active",
        "notifier_verified": lambda _p: True,
        "notify_failed": lambda _p: False,
        "merges_today": lambda _p: merges,
        "planned_files": lambda _r: ["src/app.py"],
        "act": act,
    }
    kw.update(extra)
    return shadow_pass(**kw), events, saved


def test_on_mode_hands_a_passing_pr_to_act_and_counts_it() -> None:
    calls: list[str] = []

    def act(rec: Any, pr: Any, verdict: Any, files: Any) -> str:
        calls.append(verdict.outcome)
        return "merged"

    report, events, saved = _pass("on", act=act)
    assert calls == ["merge"] and report.merged == 1 and report.left_for_owner == 0
    assert events == []  # act writes the ledger itself; the pass adds nothing
    assert len(saved) == 1
    assert "1 merged" in report.line()


def test_on_mode_without_an_act_never_records_a_merge_nothing_performed() -> None:
    report, events, _ = _pass("on", act=None)
    assert report.merged == 0 and report.left_for_owner == 1
    assert [e.extra["outcome"] for e in events] == ["left_for_owner"]


def test_shadow_mode_never_calls_act() -> None:
    def act(*_a: Any) -> str:
        raise AssertionError("shadow must not act")

    report, events, _ = _pass("shadow", act=act, merges=None)
    assert report.would_merge == 1 and report.merged == 0
    assert events[0].extra["outcome"] == "would_merge" and events[0].extra["shadow"] is True


def test_a_pr_over_the_daily_cap_is_left_for_the_owner() -> None:
    def act(*_a: Any) -> str:
        raise AssertionError("over the cap must not act")

    report, events, _ = _pass("on", act=act, merges=10)
    assert report.left_for_owner == 1
    assert "autonomy" in [g["gate"] for g in events[0].extra["gates"] if not g["passed"]]


def test_a_scope_mismatch_is_left_for_the_owner() -> None:
    def act(*_a: Any) -> str:
        raise AssertionError("out of scope must not act")

    report, events, _ = _pass("on", act=act, planned_files=lambda _r: ["docs/only.md"])
    assert report.left_for_owner == 1
    assert "scope" in [g["gate"] for g in events[0].extra["gates"] if not g["passed"]]


def test_a_failing_act_leaves_the_pr_open_and_counts_an_error() -> None:
    def act(*_a: Any) -> str:
        raise RuntimeError("no GitHub client")

    report, events, _ = _pass("on", act=act)
    assert report.errors == 1 and report.merged == 0 and events == []


def test_the_review_module_still_has_no_merge_call() -> None:
    import inspect

    import minions.autonomy.review as review_mod

    assert "merge_pull_request" not in inspect.getsource(review_mod)


# ---- the review loop is scoped to one tenant


def _decision(project: str, tenant: str | None) -> Decision:
    return Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary="s",
        rationale="r",
        diff_or_plan="p",
        proposer_role="manager",
        proposer_agent_id="manager@x",
        proposer_display_name="m",
        tenant_id=tenant,
    )


def test_the_review_loop_only_reviews_its_own_tenants_prs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = next(iter(load_active_manifests(REPO_ROOT / "projects").values()))
    source = base.source.model_copy(update={"kind": "github", "repo": "x/demo"})
    founder = base.model_copy(update={"name": "Demo", "tenant_id": None, "source": source})
    tenant = base.model_copy(update={"name": "Demo", "tenant_id": "t1", "source": source})
    monkeypatch.setattr(
        "minions.scheduled.pr_review_loop.load_active_manifests",
        lambda _d: {"Demo": founder, "t1:Demo": tenant},
    )
    store = DecisionStore(tmp_path / "d.json")
    runs = EngineerRunStore(tmp_path / "r.json")
    for tid in (None, "t1"):
        d = _decision("Demo", tid)
        store.save(d)
        runs.save(
            _rec().model_copy(
                update={"decision_id": str(d.id), "pr_number": 7 if tid else 8, "tenant_id": tid}
            ),
            project="Demo",
            tenant_id=tid,
            repo="x/demo",
        )
    opened: list[str | None] = []

    def open_github(m: Any) -> None:
        opened.append(m.tenant_id)
        return

    run_pr_review_loop(
        projects_dir=tmp_path, store=store, engineer_runs_store=runs,
        open_github_client=open_github, allow_merge=False, tenant_id="t1",
    )  # fmt: skip
    assert opened == ["t1"]
    opened.clear()
    run_pr_review_loop(
        projects_dir=tmp_path, store=store, engineer_runs_store=runs,
        open_github_client=open_github, allow_merge=False,
    )  # fmt: skip
    assert opened == [None]  # the founder cron never touches a tenant's PRs


def test_on_mode_never_merges_a_pr_someone_asked_to_change_on_github() -> None:
    def act(*_a: Any) -> str:
        raise AssertionError("a changes-requested PR must not merge")

    report, events, _ = _pass("on", act=act, rec_attrs={"gh_review_state": "changes_requested"})
    assert report.merged == 0 and report.left_for_owner == 1
    hold = [g for g in events[0].extra["gates"] if g["gate"] == "owner_hold"][0]
    assert hold["passed"] is False and "changes requested" in hold["detail"]


def test_on_mode_never_merges_a_pr_a_live_question_holds() -> None:
    def act(*_a: Any) -> str:
        raise AssertionError("a held PR must not merge")

    report, _, _ = _pass("on", act=act, held=lambda _r: True)
    assert report.merged == 0 and report.left_for_owner == 1
