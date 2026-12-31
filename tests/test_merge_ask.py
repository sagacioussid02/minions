"""A merge-ready PR left for the owner is an ask (beta design rule 4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.autonomy.gates import Gate
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.question import QuestionStatus
from minions.questions.merge_ask import MERGE_ASK, ensure_merge_ask, ready_for_owner
from minions.questions.store import QuestionStore

T0 = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)
URL = "https://github.com/duetclaude/wordtally/pull/6"


def _rec() -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id="00000000-0000-4000-8000-000000000006",
        project="wordtally",
        tenant_id="11111111-1111-4111-8111-111111111111",
        completed_at=T0,
        pr_url=URL,
        pr_number=6,
        pr_state="open",
        owner_agent_id="engineer@wordtally",
        review_status="crew_approved",
    )


def _verdict(**failed: str) -> Any:
    names = ["ci", "reviewers_on_sha", "secret_scan", "autonomy", "settings"]
    return SimpleNamespace(
        gates=[Gate(n, n not in failed, failed.get(n, "ok")) for n in names],
    )


def test_ready_only_when_built_reviewed_and_green() -> None:
    assert ready_for_owner(_verdict(settings="Merges: you merge every pull request"))
    assert not ready_for_owner(_verdict(ci="failure"))
    assert not ready_for_owner(_verdict(reviewers_on_sha="reviewed an older head"))
    assert not ready_for_owner(SimpleNamespace(gates=[]))


def test_one_ask_per_head_with_one_comment(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "q.json")
    comments: list[tuple[int, str]] = []
    rec = _rec()
    pr = SimpleNamespace(head_sha="3b05a569be8a", title="fix: countWords whitespace")

    first = ensure_merge_ask(
        rec,
        pr,
        store=store,
        comment=lambda n, b: comments.append((n, b)),
        why_not_crew="you merge every pull request",
        now=T0,
    )
    again = ensure_merge_ask(rec, pr, store=store, comment=lambda n, b: comments.append((n, b)))

    assert first is not None and again is not None and again.id == first.id
    (q,) = store.list_all()
    assert q.kind == MERGE_ASK and q.authority == "owner" and q.related_pr_url == URL
    assert "ready for you to merge" in q.question and "3b05a56" in q.question
    assert "you merge every pull request" in (q.why or "")
    assert [n for n, _ in comments] == [6]
    assert "Ready for you to merge" in comments[0][1]


def test_a_new_head_withdraws_the_old_ask(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "q.json")
    rec = _rec()
    old = ensure_merge_ask(rec, SimpleNamespace(head_sha="aaaa111", title="t"), store=store)
    new = ensure_merge_ask(rec, SimpleNamespace(head_sha="bbbb222", title="t"), store=store)

    assert old is not None and new is not None and old.id != new.id
    by_id = {q.id: q for q in store.list_all()}
    assert by_id[old.id].status is QuestionStatus.WITHDRAWN
    assert by_id[new.id].status is QuestionStatus.OPEN


def test_shadow_pass_asks_the_owner_for_a_pr_left_for_them() -> None:
    from minions.autonomy import review

    asked: list[int] = []
    rec = _rec()
    rec.reviewed_head_sha = "3b05a569be8a"
    rec.reviewers = []  # type: ignore[assignment]

    class _GH:
        def __enter__(self) -> _GH:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get_pull_request(self, _n: int) -> Any:
            return SimpleNamespace(head_sha="3b05a569be8a", labels=[], title="t")

        def list_pull_request_files(self, _n: int, per_page: int = 100) -> list[dict[str, str]]:
            return [{"filename": "src/tally/counter.py", "status": "modified", "patch": ""}]

        def get_pr_check_status(self, _n: int) -> tuple[str, None]:
            return "success", None

    original = review.evaluate

    def fake_evaluate(inputs: Any) -> Any:
        v = original(inputs)
        v.gates = [g for g in v.gates if g.name != "reviewers_on_sha"] + [
            Gate("reviewers_on_sha", True, "ok")
        ]
        return v

    review.evaluate = fake_evaluate  # type: ignore[assignment]
    try:
        review.shadow_pass(
            tenant_id=rec.tenant_id or "",
            records=[rec],
            open_github=lambda _p: _GH(),
            planner_risk=lambda _d: "low",
            save=lambda _r: None,
            record_activity=lambda _e: None,
            mode="shadow",
            ask_owner=lambda r, pr, v: (
                asked.append(r.pr_number or 0) if ready_for_owner(v) else None
            ),
        )
    finally:
        review.evaluate = original  # type: ignore[assignment]
    assert asked == [6]


def test_a_console_notifier_never_counts_as_telling_the_owner(monkeypatch: Any) -> None:
    """Printing to a job log used to mark the owner told (question asked)."""
    import pytest

    from minions import __main__ as cli

    monkeypatch.setattr("minions.notify.clerk_users.get_tenant_email", lambda _t: "o@example.com")
    monkeypatch.setenv("MINIONS_NOTIFIER", "console")
    with pytest.raises(RuntimeError, match="nothing was delivered"):
        cli._send_to_tenant("11111111-1111-4111-8111-111111111111", "s", "b")


def test_a_pr_that_stops_being_ready_loses_its_ask(tmp_path: Path) -> None:
    from minions.questions.merge_ask import withdraw_merge_asks

    store = QuestionStore(tmp_path / "q.json")
    rec = _rec()
    ask = ensure_merge_ask(rec, SimpleNamespace(head_sha="aaaa111", title="t"), store=store)
    assert ask is not None

    assert withdraw_merge_asks(rec, store=store, reason="no longer ready (reviewers_on_sha)") == 1
    (q,) = store.list_all()
    assert q.status is QuestionStatus.WITHDRAWN
    assert "reviewers_on_sha" in (q.withdrawn_reason or "")
    assert withdraw_merge_asks(rec, store=store, reason="again") == 0


def test_surface_merge_ask_names_the_failed_prerequisite_and_files_no_ask(
    tmp_path: Path,
) -> None:
    """PR-A3 Fix 4: a PR that is not independently merge-ready gets no
    misleading "ready" ask; the precise failed prerequisite (the gate's
    own name + detail) lands on the run record the owner/crew read."""
    from minions.questions.merge_ask import surface_merge_ask

    store = QuestionStore(tmp_path / "q.json")
    rec = _rec()
    pr = SimpleNamespace(head_sha="aaaa111", title="t")
    out = surface_merge_ask(rec, pr, _verdict(ci="checks failing"), store=store, now=T0)

    assert out is None
    assert store.list_all() == []
    assert rec.merge_blocked_reason is not None
    assert "ci" in rec.merge_blocked_reason and "checks failing" in rec.merge_blocked_reason


def test_surface_merge_ask_changes_requested_withdraws_and_names_it(tmp_path: Path) -> None:
    from minions.questions.merge_ask import surface_merge_ask

    store = QuestionStore(tmp_path / "q.json")
    rec = _rec()
    pr = SimpleNamespace(head_sha="aaaa111", title="t")
    ask = ensure_merge_ask(rec, pr, store=store, now=T0)
    assert ask is not None
    rec.gh_review_state = "changes_requested"
    rec.gh_changes_requested_commit = "aaaa111"

    out = surface_merge_ask(rec, pr, _verdict(), store=store, now=T0)

    assert out is None
    (q,) = store.list_all()
    assert q.status is QuestionStatus.WITHDRAWN
    assert "changes were requested" in (q.withdrawn_reason or "")
    assert rec.merge_blocked_reason is not None
    assert "changes were requested" in rec.merge_blocked_reason


def test_surface_merge_ask_ready_files_the_ask(tmp_path: Path) -> None:
    from minions.questions.merge_ask import surface_merge_ask

    store = QuestionStore(tmp_path / "q.json")
    rec = _rec()
    pr = SimpleNamespace(head_sha="aaaa111", title="t")
    ask = surface_merge_ask(rec, pr, _verdict(settings="owner merges"), store=store, now=T0)
    assert ask is not None and ask.kind == MERGE_ASK


def test_a_pr_with_requested_changes_is_not_ready_for_the_owner() -> None:
    from minions.questions.merge_ask import changes_requested

    rec = _rec()
    assert not changes_requested(rec, "aaa111")
    rec.gh_review_state = "changes_requested"
    rec.gh_changes_requested_commit = "aaa111"
    assert changes_requested(rec, "aaa111")  # nothing pushed since the request
    assert not changes_requested(rec, "bbb222")  # a repair answered it: tell the owner
    rec.gh_changes_requested_commit = None
    assert changes_requested(rec, "bbb222")  # unknown commit: hold
