"""Question deadlines sweep (openspec question-deadlines D1, D2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from minions.activity import ActivityEntry
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.sweep import (
    Clocks,
    LiveQuestion,
    QuestionSweepReport,
    owner_only_reason,
    run_question_sweep,
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
H = timedelta(hours=1)
TENANT = "tenant-a"


def _q(text: str = "Which onboarding flow ships first?", **kw: object) -> QuestionRecord:
    fields: dict[str, object] = {
        "project": "demo-site",
        "asker_role": "product_owner",
        "asker_agent_id": "product_owner@demo-site",
        "target_role": "operator",
        "question": text,
        "status": QuestionStatus.ESCALATED,
        "created_at": T0 - 10 * H,
    }
    fields.update(kw)
    return QuestionRecord.model_validate(fields)


class _World:
    """Saved records, emails and activity, plus the outside world's state."""

    def __init__(self, *questions: QuestionRecord, tenant: str = TENANT) -> None:
        self.rows: dict[UUID, tuple[str, QuestionRecord]] = {q.id: (tenant, q) for q in questions}
        self.emails: list[tuple[str, str, str]] = []
        self.activity: list[ActivityEntry] = []
        self.prs: dict[str, str] = {}
        self.decisions: dict[UUID, str] = {}
        self.queued: list[UUID] = []
        self.fail_send = False

    def add(self, q: QuestionRecord, tenant: str = TENANT) -> None:
        self.rows[q.id] = (tenant, q)

    def send(self, tenant: str, subject: str, body: str) -> None:
        if self.fail_send:
            raise RuntimeError("smtp down")
        self.emails.append((tenant, subject, body))

    def save(self, q: QuestionRecord) -> None:
        tenant, _ = self.rows[q.id]
        self.rows[q.id] = (tenant, q.model_copy(deep=True))

    def sweep(self, now: datetime, *, judge: bool = False) -> QuestionSweepReport:
        # Fresh copies, like reading the table again: nothing unsaved survives.
        items = [LiveQuestion(t, q.model_copy(deep=True)) for t, q in self.rows.values()]
        return run_question_sweep(
            items,
            now=now,
            save=self.save,
            pr_state=self.prs.get,
            decision_state=self.decisions.get,
            send=self.send,
            record=self.activity.append,
            queue_judgment=(lambda _t, q: self.queued.append(q.id)) if judge else None,
        )

    def get(self, q: QuestionRecord) -> QuestionRecord:
        return self.rows[q.id][1]


def test_ask_then_two_reminders_then_the_po_judges_once() -> None:
    q = _q()
    w = _World(q)

    r = w.sweep(T0)
    saved = w.get(q)
    assert r.asked == [str(q.id)] and len(w.emails) == 1
    assert saved.status is QuestionStatus.ASKED and saved.authority == "po"
    assert saved.asked_at == T0 and saved.decide_at == T0 + 96 * H
    assert "the Product Owner decides" in w.emails[0][2]

    for now in (T0 + H, T0 + 23 * H):
        assert not w.sweep(now).changed
    w.sweep(T0 + 24 * H)
    assert w.get(q).nudges_sent == 1 and len(w.emails) == 2
    assert not w.sweep(T0 + 25 * H).changed  # never twice for the same step
    w.sweep(T0 + 72 * H)
    assert w.get(q).nudges_sent == 2 and len(w.emails) == 3
    assert not w.sweep(T0 + 90 * H).changed

    for now in (T0 + 96 * H, T0 + 97 * H, T0 + 119 * H):
        w.sweep(now, judge=True)
    assert w.queued == [q.id]  # however many sweeps run
    assert w.get(q).judgment_queued_at == T0 + 96 * H
    assert len(w.emails) == 3  # at most three emails before a decision
    assert [e.event for e in w.activity] == [
        "question_asked",
        "question_nudged",
        "question_nudged",
        "question_judgment_queued",
    ]


def test_without_a_judge_the_due_question_waits_unchanged() -> None:
    q = _q()
    w = _World(q)
    w.sweep(T0)
    r = w.sweep(T0 + 100 * H)
    assert r.judgment_due == [str(q.id)]
    assert w.get(q).status is QuestionStatus.ASKED and w.get(q).judgment_queued_at is None


def test_answered_question_is_left_alone() -> None:
    q = _q()
    w = _World(q)
    w.sweep(T0)
    answered = w.get(q).model_copy(update={"status": QuestionStatus.ANSWERED, "answer": "A"})
    w.save(answered)
    for now in (T0 + 24 * H, T0 + 96 * H):
        assert not w.sweep(now, judge=True).changed
    assert w.queued == [] and len(w.emails) == 1


def test_late_sweep_sends_one_reminder_for_the_missed_steps() -> None:
    q = _q()
    w = _World(q)
    w.sweep(T0)
    w.sweep(T0 + 80 * H)
    assert w.get(q).nudges_sent == 2 and len(w.emails) == 2


def test_role_question_joins_the_po_bucket_after_24_hours() -> None:
    q = _q(status=QuestionStatus.OPEN, target_role="manager", created_at=T0)
    w = _World(q)
    assert not w.sweep(T0 + 23 * H).changed
    w.sweep(T0 + 24 * H)
    assert w.get(q).status is QuestionStatus.ASKED and len(w.emails) == 1


@pytest.mark.parametrize(
    ("state", "reason"),
    [("merged", "PR merged"), ("closed", "PR closed")],
)
def test_question_on_a_settled_pr_is_withdrawn_quietly(state: str, reason: str) -> None:
    url = "https://github.com/acme-labs/demo-site/pull/12"
    q = _q("Two rounds of changes requested; how should we proceed?", related_pr_url=url)
    w = _World(q)
    w.prs[url] = state
    r = w.sweep(T0)
    saved = w.get(q)
    assert r.withdrawn == [str(q.id)] and saved.status is QuestionStatus.WITHDRAWN
    assert saved.withdrawn_reason == reason
    assert w.emails == []  # moot questions don't email
    assert w.activity[0].event == "question_withdrawn"


def test_unknown_or_open_pr_is_not_moot() -> None:
    url = "https://github.com/acme-labs/demo-site/pull/12"
    q = _q(related_pr_url=url)
    w = _World(q)  # pr_state returns None: unknown
    assert w.sweep(T0).asked == [str(q.id)]
    q2 = _q(related_pr_url=url + "3")
    w2 = _World(q2)
    w2.prs[url + "3"] = "open"
    assert w2.sweep(T0).asked == [str(q2.id)]


@pytest.mark.parametrize("status", ["rejected", "timed_out"])
def test_abandoned_decision_withdraws_its_question(status: str) -> None:
    d = uuid4()
    q = _q(related_decision_id=d)
    w = _World(q)
    w.decisions[d] = status
    assert w.sweep(T0).withdrawn == [str(q.id)]
    assert w.get(q).withdrawn_reason == f"Decision {status}"


@pytest.mark.parametrize("status", ["pending", "approved", "executed"])
def test_live_or_shipped_decision_keeps_its_question(status: str) -> None:
    # A product question raised while planning a sprint still stands after
    # the sprint shipped without its answer.
    d = uuid4()
    q = _q("Who is the primary target user segment?", related_decision_id=d)
    w = _World(q)
    w.decisions[d] = status
    assert w.sweep(T0).asked == [str(q.id)]


def test_newer_duplicate_is_withdrawn_and_the_older_one_asked() -> None:
    old = _q("Who is the primary user?", created_at=T0 - 48 * H)
    new = _q("  who is the PRIMARY user ", created_at=T0 - 2 * H)
    other_project = _q("Who is the primary user?", project="other-site")
    w = _World(old, new, other_project)
    r = w.sweep(T0)
    assert r.withdrawn == [str(new.id)]
    assert w.get(new).withdrawn_reason == f"same question as {str(old.id)[:8]}"
    assert set(r.asked) == {str(old.id), str(other_project.id)}


def test_same_text_about_different_prs_is_not_a_duplicate() -> None:
    a = _q(
        "Needs a human decision.", related_pr_url="https://github.com/acme-labs/demo-site/pull/1"
    )
    b = _q(
        "Needs a human decision.", related_pr_url="https://github.com/acme-labs/demo-site/pull/2"
    )
    assert len(_World(a, b).sweep(T0).asked) == 2


def test_budget_question_is_high_risk_and_dropped_if_unanswered() -> None:
    q = _q("Should we raise the monthly budget to cover the new model?")
    w = _World(q)
    w.sweep(T0)
    saved = w.get(q)
    assert saved.risk == "high" and saved.authority == "owner"
    assert "owner-only topic: budget" in (saved.risk_reason or "")
    assert "it is dropped" in w.emails[0][2]

    w.sweep(T0 + 24 * H)
    w.sweep(T0 + 72 * H)
    r = w.sweep(T0 + 96 * H, judge=True)
    saved = w.get(q)
    assert r.dropped == [str(q.id)] and saved.status is QuestionStatus.DROPPED
    assert w.queued == []  # no PO or CTO decides it
    assert "no answer by" in (saved.dropped_reason or "")
    assert "dropped" in w.emails[-1][1] and len(w.emails) == 4
    assert not w.sweep(T0 + 200 * H).changed  # dropped is closed: no more email


@pytest.mark.parametrize(
    ("text", "context", "high"),
    [
        ("Can we rotate the deploy credentials?", None, True),
        ("Which license should the SDK use?", None, True),
        ("Do we accept the vendor's terms of service?", None, True),
        ("Should the fix edit agents/safety.py?", None, True),
        ("Which fix should we ship?", "touches src/minions/incidents/redaction.py", True),
        ("Which onboarding flow ships first?", "the prompt used 12k tokens", False),
        ("Close the stale PR?", None, False),
    ],
)
def test_owner_only_rules(text: str, context: str | None, high: bool) -> None:
    assert (owner_only_reason(_q(text, context=context)) is not None) is high


def test_backlog_becomes_one_email_per_workspace() -> None:
    w = _World(*[_q(f"Question number {i}?") for i in range(40)])
    for i in range(3):
        w.add(_q(f"Their question {i}?"), tenant="tenant-b")
    r = w.sweep(T0)
    assert len(r.asked) == 43 and r.emails == 2
    by_tenant = {t: (subj, body) for t, subj, body in w.emails}
    assert by_tenant[TENANT][0] == "[minions] 40 questions need your answer"
    assert by_tenant["tenant-b"][0] == "[minions] 3 questions need your answer"
    # A workspace's email carries only its own questions.
    assert "Question number" not in by_tenant["tenant-b"][1]
    assert "Their question" not in by_tenant[TENANT][1]


def test_failed_email_saves_nothing_and_is_retried() -> None:
    q = _q()
    w = _World(q)
    w.fail_send = True
    r = w.sweep(T0)
    assert r.errors and r.asked == [] and w.get(q).status is QuestionStatus.ESCALATED
    w.fail_send = False
    assert w.sweep(T0 + H).asked == [str(q.id)] and len(w.emails) == 1


def test_one_broken_workspace_does_not_stop_the_others() -> None:
    w = _World(_q())
    w.add(_q("B?"), tenant="tenant-b")
    sent: list[str] = []

    def send(tenant: str, _s: str, _b: str) -> None:
        if tenant == TENANT:
            raise RuntimeError("no email on file")
        sent.append(tenant)

    items = [LiveQuestion(t, q) for t, q in w.rows.values()]
    r = run_question_sweep(
        items, now=T0, save=w.save, pr_state=lambda _u: None,
        decision_state=lambda _d: None, send=send,
    )  # fmt: skip
    assert sent == ["tenant-b"] and len(r.asked) == 1 and len(r.errors) == 1


def test_closed_statuses_are_ignored() -> None:
    qs = [
        _q(status=s)
        for s in (QuestionStatus.ANSWERED, QuestionStatus.CANCELLED, QuestionStatus.DECIDED)
    ]
    assert not _World(*qs).sweep(T0).changed


def test_old_rows_without_the_new_fields_still_parse() -> None:
    raw = {
        "id": str(uuid4()),
        "project": "demo-site",
        "asker_role": "engineer",
        "asker_agent_id": "engineer@demo-site",
        "target_role": "operator",
        "question": "Q?",
        "status": "escalated",
        "created_at": "2026-06-01T00:00:00Z",
        "escalated_at": "2026-06-01T00:00:00Z",
    }
    q = QuestionRecord.model_validate(raw)
    assert q.asked_at is None and q.nudges_sent == 0 and q.live


def test_clocks_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_QUESTION_NUDGE_HOURS", "12,48")
    monkeypatch.setenv("MINIONS_QUESTION_DECIDE_AFTER_HOURS", "60")
    c = Clocks.from_env()
    assert c.nudges == (12 * H, 48 * H) and c.decide_after == 60 * H
    monkeypatch.setenv("MINIONS_QUESTION_DECIDE_AFTER_HOURS", "24")  # before the last nudge
    assert Clocks.from_env().decide_after == 49 * H
    monkeypatch.setenv("MINIONS_QUESTION_NUDGE_HOURS", "soon")
    assert Clocks.from_env().nudges == Clocks().nudges


# ---- project-direction B3: a direction meeting's questions ----------------------


def test_a_direction_question_is_asked_at_once_with_a_72_hour_window() -> None:
    q = _q(
        "Who is the first user?",
        status=QuestionStatus.OPEN,
        created_at=T0 - H,  # an hour old: a role's question would still wait a day
        direction_id="dir-1",
        why="The vision depends on it.",
        default_answer="Solo developers.",
    )
    w = _World(q)
    w.sweep(T0)
    got = w.get(q)
    assert got.status is QuestionStatus.ASKED
    assert got.decide_at == T0 + 72 * H
    (_, _, body) = w.emails[0]
    assert "Product Owner, Project team asks" in body
    assert "Why: The vision depends on it." in body
    assert "If you don't answer: Solo developers." in body
    # The record's default is the one consequence line; the composer's
    # direction text is not appended as a second "if you don't answer".
    assert body.count("If you don't answer") == 1


def test_a_direction_question_past_its_deadline_is_left_to_the_direction_meeting() -> None:
    q = _q(
        "Who is the first user?",
        status=QuestionStatus.ASKED,
        asked_at=T0 - 80 * H,
        nudges_sent=2,
        decide_at=T0 - H,
        direction_id="dir-1",
        default_answer="Solo developers.",
    )
    w = _World(q)
    report = w.sweep(T0, judge=True)
    assert w.queued == [] and report.dropped == []
    assert w.get(q).status is QuestionStatus.ASKED


# --- beta design rule 4: merge asks and goal reminders ---------------------------


def test_merge_ask_is_asked_at_once_reminded_and_never_judged_or_dropped() -> None:
    q = _q(
        'PR #6 "fix: countWords" is ready for you to merge.',
        kind="merge_pr",
        status=QuestionStatus.OPEN,
        created_at=T0,
        related_pr_url="https://github.com/duetclaude/wordtally/pull/6",
    )
    w = _World(q)
    w.prs[q.related_pr_url] = "open"  # type: ignore[index]

    r = w.sweep(T0)
    saved = w.get(q)
    assert r.asked == [str(q.id)] and len(w.emails) == 1
    assert saved.status is QuestionStatus.ASKED and saved.authority == "owner"
    assert saved.decide_at is None

    w.sweep(T0 + 24 * H)
    w.sweep(T0 + 72 * H)
    assert w.get(q).nudges_sent == 2 and len(w.emails) == 3
    for now in (T0 + 100 * H, T0 + 300 * H):
        w.sweep(now, judge=True)
    assert w.queued == []
    assert w.get(q).status is QuestionStatus.ASKED

    w.prs[q.related_pr_url] = "merged"  # type: ignore[index]
    w.sweep(T0 + 301 * H)
    assert w.get(q).status is QuestionStatus.WITHDRAWN


def test_floor_waiver_is_asked_at_once_reminded_and_never_judged_or_dropped() -> None:
    """Delivery-floor D3: a waiver is the owner's act or it does not exist —
    the same exclusions as merge_pr."""
    q = _q(
        "Sprint 1 closed below its delivery floor: 0 crew-ready of a target of 1. Waive it?",
        kind="floor_waiver",
        status=QuestionStatus.OPEN,
        created_at=T0,
    )
    w = _World(q)

    r = w.sweep(T0)
    saved = w.get(q)
    assert r.asked == [str(q.id)] and len(w.emails) == 1
    assert saved.status is QuestionStatus.ASKED and saved.authority == "owner"
    assert saved.decide_at is None

    w.sweep(T0 + 24 * H)
    w.sweep(T0 + 72 * H)
    assert w.get(q).nudges_sent == 2 and len(w.emails) == 3
    for now in (T0 + 100 * H, T0 + 300 * H):
        w.sweep(now, judge=True)
    assert w.queued == []
    assert w.get(q).status is QuestionStatus.ASKED


def test_sprint_goal_past_its_deadline_is_still_reminded() -> None:
    """hello-minions, Dec 18: the goal question's deadline was 30 minutes
    after it was asked, and the sweep skipped it from then on, so the owner
    heard nothing more while planning waited on it."""
    q = _q(
        "Is this the goal for sprint 25?",
        kind="sprint_goal",
        status=QuestionStatus.ASKED,
        asked_at=T0,
        authority="po",
        decide_at=T0 + 0.5 * H,
    )
    w = _World(q)
    w.sweep(T0 + 24 * H, judge=True)
    assert w.get(q).nudges_sent == 1 and len(w.emails) == 1
    w.sweep(T0 + 72 * H, judge=True)
    assert w.get(q).nudges_sent == 2
    assert w.queued == []  # still settled by planning, never the PO meeting
