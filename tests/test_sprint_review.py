"""The sprint_review owner ask at sprint close (delivery-floor task 4, D5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from minions.activity import ActivityEntry
from minions.learning.sprint_close import apply_sprint_review_thumbs
from minions.learning.store import AgentLearningStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.service import answer_question
from minions.questions.store import QuestionStore
from minions.questions.sweep import LiveQuestion, run_question_sweep
from minions.sprint_audit.floor import evaluate_floors
from minions.sprint_audit.rules import PrFile
from minions.sprints.window import SprintWindow

T = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
CODE = (PrFile("src/a.py", 40, 2, "@@\n+x"),)


def decision(n: int = 2) -> Decision:
    return Decision(
        type=DecisionType.FEATURE, project="demo", title=f"Sprint {n}", summary="s",
        rationale="r", risk="low", status=DecisionStatus.EXECUTED, sprint_number=n,
        tenant_id=T, proposer_role="manager", proposer_agent_id="manager@demo",
        created_at=NOW,
    )  # fmt: skip


from minions.models.task import Task  # noqa: E402


def task(d: Decision, title: str, pr: int | None, **kw: Any) -> Task:
    base: dict[str, Any] = {
        "decision_id": d.id,
        "project": d.project,
        "category": "feature",
        "title": title,
        "description": "d",
        "owner_role": "engineer",
        "status": "review",
        "pr_number": pr,
        "pr_url": f"https://github.com/o/r/pull/{pr}" if pr else None,
    }
    base.update(kw)
    return Task(**base)


def verdict() -> SimpleNamespace:
    gates = {"ci": True, "reviewers_on_sha": True, "secret_scan": True}
    return SimpleNamespace(gates=[SimpleNamespace(name=k, passed=v) for k, v in gates.items()])


def merge_ask_q(pr: int) -> QuestionRecord:
    return QuestionRecord(
        project="demo", asker_role="crew", asker_agent_id="crew@demo",
        target_role="operator", question="merge?", kind="merge_pr",
        related_pr_number=pr, related_pr_url=f"https://github.com/o/r/pull/{pr}",
        status=QuestionStatus.ASKED, asked_at=NOW,
    )  # fmt: skip


class GH:
    def __init__(self, prs: dict[int, bool]) -> None:
        self.prs = prs

    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(merged=self.prs[n], head_sha="abc123")

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return [{"filename": "src/a.py", "additions": 40, "deletions": 2, "patch": "@@\n+x"}]


def history_for(records: list[ActivityEntry]) -> Any:
    """The ``floor_history`` seam over a record list, oldest first."""
    return lambda decision_id: [e for e in records if e.decision_id == str(decision_id)]


def run_sweep(
    *,
    d: Decision,
    tasks: list[Task],
    gh_prs: dict[int, bool],
    crew_merging: bool,
    qs: list[QuestionRecord],
    saved: list[QuestionRecord],
    closed: bool = True,
) -> list[Any]:
    records: list[ActivityEntry] = []
    window = SprintWindow(NOW - timedelta(hours=2), NOW - timedelta(hours=1))
    return evaluate_floors(
        decisions=[d],
        tasks_for=lambda _d: tasks,
        github_for=lambda _d: GH(gh_prs),
        questions=qs,
        save_question=lambda q: (saved.append(q), qs.append(q)),
        run_for=lambda _t: None,
        verdict_for=lambda _d, _n, _h: verdict(),
        crew_merging_for=lambda _d: crew_merging,
        is_closed=lambda _d, _t: closed,
        window_for=lambda _d: window,
        floor_history=history_for(records),
        record=records.append,
        now=NOW,
    )


def reviews(saved: list[QuestionRecord]) -> list[QuestionRecord]:
    return [q for q in saved if q.kind == "sprint_review"]


# --- filing + snapshot ----------------------------------------------------------


def test_one_review_ask_per_sprint_across_two_sweeps_merged_basis() -> None:
    d = decision()
    t1, t2 = task(d, "Add export", 7), task(d, "Fix totals", 8)
    qs: list[QuestionRecord] = []
    saved: list[QuestionRecord] = []
    # Crew merging on: basis is merged. PR 7 merged, PR 8 crew-ready only.
    for _ in range(2):
        run_sweep(
            d=d, tasks=[t1, t2], gh_prs={7: True, 8: False},
            crew_merging=True, qs=qs, saved=saved,
        )  # fmt: skip
    asks = reviews(saved)
    assert len(asks) == 1
    ask_q = asks[0]
    assert ask_q.related_decision_id == d.id
    assert ask_q.authority == "owner"
    # Snapshot lists exactly the shipped orders: merged only under merged basis.
    assert ask_q.filed_snapshot is not None
    orders = ask_q.filed_snapshot["orders"]
    assert orders == [
        {
            "task_id": str(t1.id),
            "title": "Add export",
            "pr_number": 7,
            "pr_url": "https://github.com/o/r/pull/7",
        }
    ]
    assert "Add export" in ask_q.question and "PR #7" in ask_q.question
    assert "Fix totals" not in ask_q.question
    assert "Look into next:" in ask_q.question


def test_snapshot_includes_crew_ready_under_crew_ready_basis() -> None:
    d = decision()
    t1, t2 = task(d, "Add export", 7), task(d, "Fix totals", 8)
    qs: list[QuestionRecord] = [merge_ask_q(7), merge_ask_q(8)]
    saved: list[QuestionRecord] = []
    # Crew merging off: basis crew_ready. PR 7 merged, PR 8 ready-unmerged.
    run_sweep(
        d=d, tasks=[t1, t2], gh_prs={7: True, 8: False},
        crew_merging=False, qs=qs, saved=saved,
    )  # fmt: skip
    asks = reviews(saved)
    assert len(asks) == 1
    orders = (asks[0].filed_snapshot or {})["orders"]
    assert [o["pr_number"] for o in orders] == [7, 8]
    assert [o["task_id"] for o in orders] == [str(t1.id), str(t2.id)]
    assert "Fix totals" in asks[0].question


def test_review_lists_a_replan_replacement_as_partial() -> None:
    d = decision()
    t1 = task(d, "Replan (partial): Add export", 7, payload={"replan_partial": True})
    t2 = task(d, "Fix totals", 8)
    qs: list[QuestionRecord] = []
    saved: list[QuestionRecord] = []
    run_sweep(
        d=d, tasks=[t1, t2], gh_prs={7: True, 8: True},
        crew_merging=True, qs=qs, saved=saved,
    )  # fmt: skip
    asks = reviews(saved)
    assert len(asks) == 1
    orders = (asks[0].filed_snapshot or {})["orders"]
    by_pr = {o["pr_number"]: o for o in orders}
    assert by_pr[7]["partial"] is True
    assert "partial" not in by_pr[8]
    assert "Replan (partial): Add export (PR #7) (partial)" in asks[0].question
    assert "(partial)" not in asks[0].question.splitlines()[2]  # the Fix totals line


def test_no_review_ask_until_the_sprint_closes() -> None:
    d = decision()
    t1 = task(d, "Add export", 7)
    qs: list[QuestionRecord] = []
    saved: list[QuestionRecord] = []
    run_sweep(
        d=d, tasks=[t1], gh_prs={7: True}, crew_merging=True, qs=qs, saved=saved, closed=False
    )
    assert reviews(saved) == []


# --- sweep exclusions -----------------------------------------------------------


def _filed_review(tmp_path: Path) -> tuple[QuestionStore, QuestionRecord]:
    store = QuestionStore(tmp_path / "questions.json")
    d = decision()
    t1 = task(d, "Add export", 7)
    qs: list[QuestionRecord] = []
    saved: list[QuestionRecord] = []
    run_sweep(d=d, tasks=[t1], gh_prs={7: True}, crew_merging=True, qs=qs, saved=saved)
    q = reviews(saved)[0]
    store.save(q)
    return store, q


def test_unanswered_review_is_asked_reminded_and_never_judged_or_dropped(
    tmp_path: Path,
) -> None:
    store, q = _filed_review(tmp_path)
    sent: list[tuple[str, str, str]] = []
    judged: list[str] = []

    def sweep(now: datetime) -> Any:
        return run_question_sweep(
            [LiveQuestion(T, store.get(q.id))],  # type: ignore[arg-type]
            now=now,
            save=store.save,
            pr_state=lambda _url: None,
            decision_state=lambda _id: None,
            send=lambda t, s, b: sent.append((t, s, b)),
            queue_judgment=lambda _t, question: judged.append(str(question.id)),
        )

    # Asked at once (no 24h adopt wait), with no deadline.
    sweep(NOW)
    got = store.get(q.id)
    assert got is not None and got.status is QuestionStatus.ASKED
    assert got.asked_at == NOW and got.decide_at is None and got.authority == "owner"
    assert len(sent) == 1
    # Far past every deadline: reminded, never judged, never dropped.
    later = NOW + timedelta(days=30)
    report = sweep(later)
    got = store.get(q.id)
    assert got is not None and got.status is QuestionStatus.ASKED
    assert got.nudges_sent >= 1
    assert judged == [] and report.judgment_queued == [] and report.dropped == []


# --- answer parsing ---------------------------------------------------------------


def _answer(tmp_path: Path, text: str) -> QuestionRecord:
    store, q = _filed_review(tmp_path)
    return answer_question(q.id, store=store, answer=text, answered_by="operator")


def test_answer_parses_into_the_pinned_shape(tmp_path: Path) -> None:
    store, q = _filed_review(tmp_path)
    orders = (q.filed_snapshot or {})["orders"]
    task_id = orders[0]["task_id"]
    answered = answer_question(
        q.id,
        store=store,
        answer="Add export 👍\nLook into next: check the totals math",
        answered_by="operator",
    )
    assert answered.status is QuestionStatus.ANSWERED
    assert answered.approval_revision == {
        "thumbs": {task_id: "up"},
        "look_into": "check the totals math",
    }


def test_answer_parses_pr_refs_and_only_mentioned_orders(tmp_path: Path) -> None:
    d = decision()
    t1, t2 = task(d, "Add export", 7), task(d, "Fix totals", 8)
    qs: list[QuestionRecord] = []
    saved: list[QuestionRecord] = []
    run_sweep(d=d, tasks=[t1, t2], gh_prs={7: True, 8: True}, crew_merging=True, qs=qs, saved=saved)
    q = reviews(saved)[0]
    store = QuestionStore(tmp_path / "questions.json")
    store.save(q)
    answered = answer_question(
        q.id,
        store=store,
        answer="PR #7: thumbs up, PR #8: down — the totals are wrong",
        answered_by="operator",
    )
    assert answered.approval_revision is not None
    assert answered.approval_revision["thumbs"] == {str(t1.id): "up", str(t2.id): "down"}
    # No marker and no free segment: nothing left for the look-into.
    assert answered.approval_revision["look_into"] == ""


def test_answer_with_no_thumbs_keeps_free_text_as_look_into(tmp_path: Path) -> None:
    answered = _answer(tmp_path, "Mostly fine, but the export felt slow")
    assert answered.approval_revision == {
        "thumbs": {},
        "look_into": "Mostly fine, but the export felt slow",
    }


def test_unparseable_answer_stores_empty_thumbs_without_raising(tmp_path: Path) -> None:
    answered = _answer(tmp_path, "🤷")
    assert answered.approval_revision == {"thumbs": {}, "look_into": "🤷"}


def test_non_review_answers_keep_the_standard_approval_revision(tmp_path: Path) -> None:
    store = QuestionStore(tmp_path / "questions.json")
    other = QuestionRecord(
        project="demo", asker_role="crew", asker_agent_id="crew@demo",
        target_role="operator", question="merge?", kind="merge_pr",
    )  # fmt: skip
    store.save(other)
    answered = answer_question(other.id, store=store, answer="yes", answered_by="operator")
    assert answered.approval_revision is not None
    assert "thumbs" not in answered.approval_revision


# --- task 7 integration -----------------------------------------------------------


def test_answered_review_drives_the_learning_supersede(tmp_path: Path) -> None:
    from minions.learning.sprint_close import write_sprint_close_learnings

    d = decision()
    t1 = task(d, "Add export", 7, status="done")
    qs: list[QuestionRecord] = []
    saved: list[QuestionRecord] = []
    run_sweep(d=d, tasks=[t1], gh_prs={7: True}, crew_merging=True, qs=qs, saved=saved)
    q = reviews(saved)[0]
    qstore = QuestionStore(tmp_path / "questions.json")
    qstore.save(q)
    answered = answer_question(q.id, store=qstore, answer="Add export 👎", answered_by="operator")
    learning = AgentLearningStore(tmp_path / "learning.json")
    write_sprint_close_learnings(project="demo", tasks=[t1], store=learning)
    saved_rows = apply_sprint_review_thumbs(
        project="demo", questions=[answered], tasks=[t1], store=learning
    )
    assert len(saved_rows) == 1
    assert "owner gave 'Add export' a thumbs down" in saved_rows[0].fact
