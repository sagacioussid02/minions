"""The owner's answer to a merge ask is carried out (beta R6)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.question import QuestionStatus
from minions.questions.merge_answers import apply_merge_answers, parse_merge_answer
from minions.questions.merge_ask import ensure_merge_ask
from minions.questions.store import QuestionStore
from minions.scheduled.fix_decision import _fix_decision_plan, note_repair_pushed

T0 = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
TENANT = "11111111-1111-4111-8111-111111111111"
URL = "https://github.com/minionsy/ts-tally/pull/5"
HEAD = "9c07b21aa0b1c2d3"
FEEDBACK = (
    "This still loses the remainder cents: splitEqually now floors, and the new "
    "test computes the remainder itself, so it can't fail."
)


def _rec() -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id="00000000-0000-4000-8000-000000000005",
        project="ts-tally",
        tenant_id=TENANT,
        completed_at=T0,
        pr_url=URL,
        pr_number=5,
        pr_state="open",
        branch_name="minions/ts-tally-5",
        review_status="crew_approved",
        reviewed_head_sha=HEAD,
        followup_attempts=2,
        files_changed=["src/index.ts"],
    )


class _Runs:
    def __init__(self) -> None:
        self.saved: list[EngineerRunRecord] = []

    def update(self, record: EngineerRunRecord) -> None:
        self.saved.append(record)


class _GH:
    def __init__(self, head: str = HEAD) -> None:
        self.head = head
        self.comments: list[str] = []
        self.closed: list[int] = []

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(head_sha=self.head)

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def close_pull_request(self, *, number: int) -> None:
        self.closed.append(number)


def _asked(tmp_path: Path, answer: str) -> tuple[QuestionStore, EngineerRunRecord]:
    store = QuestionStore(tmp_path / "q.json")
    rec = _rec()
    q = ensure_merge_ask(
        rec, SimpleNamespace(head_sha=HEAD, title="fix"), store=store, comment=None, now=T0
    )
    assert q is not None
    q.status = QuestionStatus.ANSWERED
    q.answer = answer
    store.save(q)
    return store, rec


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("yes", "merge"),
        ("Merge it.", "merge"),
        ("LGTM!", "merge"),
        ("close", "close"),
        ("Close this PR", "close"),
        ("no", "hold"),
        ("Not yet.", "hold"),
        ("no, the README example is wrong", "changes"),
        ("Yes, but rename splitEvenly first", "changes"),
        ("don't merge, close it later after the fix", "changes"),
        (FEEDBACK, "changes"),
        ("  ", None),
        (None, None),
    ],
)
def test_only_a_plain_yes_or_close_is_one(text: str | None, want: str | None) -> None:
    assert parse_merge_answer(text) == want


def test_written_feedback_becomes_a_repair_with_the_owners_words(tmp_path: Path) -> None:
    store, rec = _asked(tmp_path, FEEDBACK)
    runs, gh = _Runs(), _GH()
    out = apply_merge_answers(
        tenant_id=TENANT,
        records=[rec],
        questions_store=store,
        engineer_runs_store=runs,
        open_github=lambda _p: gh,
        now=T0,
    )
    assert [o.status for o in out] == ["applied"] and out[0].action == "changes"
    assert rec.review_status == "changes_requested" and rec.reviewed_head_sha == HEAD
    assert rec.followup_attempts == 0 and rec.owner_feedback == FEEDBACK
    assert "owner asked for changes" in gh.comments[0] and "remainder cents" in gh.comments[0]
    assert runs.saved == [rec]
    plan = _fix_decision_plan(rec, review_id=f"crew:{HEAD}")
    assert "The owner's answer (binding)" in plan and "can't fail" in plan

    # Carried out once: a second pass does nothing.
    again = apply_merge_answers(
        tenant_id=TENANT,
        records=[rec],
        questions_store=store,
        engineer_runs_store=runs,
        open_github=lambda _p: gh,
        now=T0,
    )
    assert again == [] and len(gh.comments) == 1

    # The repair's push answers the feedback; the next ask starts clean.
    note_repair_pushed(rec, new_head_sha="abc")
    assert rec.owner_feedback is None


def test_close_closes_the_pr(tmp_path: Path) -> None:
    store, rec = _asked(tmp_path, "close it")
    gh = _GH()
    out = apply_merge_answers(
        tenant_id=TENANT,
        records=[rec],
        questions_store=store,
        engineer_runs_store=_Runs(),
        open_github=lambda _p: gh,
    )
    assert out[0].action == "close" and gh.closed == [5] and rec.pr_state == "closed"


def test_a_yes_changes_nothing_here(tmp_path: Path) -> None:
    store, rec = _asked(tmp_path, "yes")
    gh = _GH()
    out = apply_merge_answers(
        tenant_id=TENANT,
        records=[rec],
        questions_store=store,
        engineer_runs_store=_Runs(),
        open_github=lambda _p: gh,
    )
    assert out[0].status == "skipped" and rec.review_status == "crew_approved"
    assert gh.comments == [] and gh.closed == []


def test_an_answer_about_an_older_head_is_withdrawn_not_applied(tmp_path: Path) -> None:
    store, rec = _asked(tmp_path, FEEDBACK)
    gh = _GH(head="ffff000011112222")
    out = apply_merge_answers(
        tenant_id=TENANT,
        records=[rec],
        questions_store=store,
        engineer_runs_store=_Runs(),
        open_github=lambda _p: gh,
    )
    assert out[0].status == "withdrawn" and rec.review_status == "crew_approved"
    assert store.list_all()[0].status is QuestionStatus.WITHDRAWN and gh.comments == []


def test_another_tenants_pr_is_not_touched(tmp_path: Path) -> None:
    store, rec = _asked(tmp_path, FEEDBACK)
    out = apply_merge_answers(
        tenant_id="22222222-2222-4222-8222-222222222222",
        records=[rec],
        questions_store=store,
        engineer_runs_store=_Runs(),
        open_github=lambda _p: _GH(),
    )
    assert out == [] and rec.review_status == "crew_approved"
