"""Beta R6: rulings are actions.

wordtally #5 used its two repair attempts and was escalated. The escalation
asked the owner to "reset the review round / retry counters", but nothing in
the worker ever read an answer, so the PR could only wait. These tests pin
the executor: an answered or decided escalation is carried out once.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.judgment import Proposal
from minions.questions.rulings import (
    apply_pr_rulings,
    normalize_pr_action,
    parse_pr_action,
)
from minions.questions.store import QuestionStore

T0 = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
TENANT = "9d24dd7e-0000-4000-8000-000000000001"

# PR-A3c: an effectful ruling now requires a complete PR identity on the
# question — a ruling with NO identity is denied, never routed (Dot's
# post-#746 probe 1). The tests below that pin an effectful action being
# carried out therefore carry the run's full identity explicitly; they
# previously encoded the no-identity defect as expected behavior.
_PR_IDENTITY: dict[str, Any] = {
    "related_pr_url": "https://github.com/duetclaude/wordtally/pull/5",
    "related_pr_repo": "duetclaude/wordtally",
    "related_pr_number": 5,
    "blocks": "pr:https://github.com/duetclaude/wordtally/pull/5",
}


class _GH:
    def __init__(self) -> None:
        self.comments: list[str] = []
        self.closed: list[int] = []

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def close_pull_request(self, *, number: int) -> None:
        self.closed.append(number)


def _manifest() -> Any:
    return SimpleNamespace(name="wordtally", source=SimpleNamespace(repo="duetclaude/wordtally"))


def _setup(
    tmp_path: Path, question: QuestionRecord, **rec: Any
) -> tuple[EngineerRunStore, QuestionStore, EngineerRunRecord]:
    runs = EngineerRunStore(tmp_path / "runs.json")
    questions = QuestionStore(tmp_path / "q.json")
    questions.save(question)
    fields: dict[str, Any] = {
        "decision_id": str(uuid4()),
        "project": "wordtally",
        "tenant_id": TENANT,
        "completed_at": T0,
        "pr_url": "https://github.com/duetclaude/wordtally/pull/5",
        "pr_number": 5,
        "pr_state": "open",
        "followup_attempts": 2,
        "review_round": 3,
        "escalated_question_id": str(question.id),
    }
    fields.update(rec)
    record = EngineerRunRecord(**fields)
    runs.update(record)
    return runs, questions, record


def _settled(q: QuestionRecord, kw: dict[str, Any]) -> QuestionRecord:
    """Repair B round 2: a settled question carries the approval revision
    captured at settle time, as the real answer and decide paths do."""
    from minions.questions.view import snapshot_facts

    if q.status in (QuestionStatus.ANSWERED, QuestionStatus.DECIDED) and (
        "approval_revision" not in kw
    ):
        q.approval_revision = snapshot_facts(q)
    return q


def _question(status: QuestionStatus, **kw: Any) -> QuestionRecord:
    q = QuestionRecord(
        project="wordtally",
        asker_role="fix_decision",
        asker_agent_id="fix_decision@wordtally",
        target_role="operator",
        question="PR #5 used its repair attempts.",
        status=status,
        **kw,
    )
    return _settled(q, kw)


def _apply(
    runs: EngineerRunStore,
    questions: QuestionStore,
    gh: _GH,
    *,
    dry_run: bool = False,
    settings_for: Any = None,
) -> list[Any]:
    return apply_pr_rulings(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},
        questions_store=questions,
        engineer_runs_store=runs,
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=T0,
        dry_run=dry_run,
        settings_for=settings_for,
    )


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("Reset the counters and try again", "another_round"),
        ("another round please", "another_round"),
        ("close it", "close"),
        ("Close this PR, the approach is wrong", "close"),
        ("Leave it, I'll merge it myself", "leave"),
        ("keep it open", "leave"),
        ("don't close it, give it another round", "another_round"),
        ("hmm, not sure", None),
        ("close it or retry, your call", None),
        ("", None),
    ],
)
def test_written_answers_map_to_one_action(text: str, action: str | None) -> None:
    assert parse_pr_action(text) == action


def test_model_values_are_normalized() -> None:
    assert normalize_pr_action("Another round") == "another_round"
    assert normalize_pr_action("CLOSE") == "close"
    # D-A1: "merge" is a typed action only — normalize (the structured
    # path) accepts it; parse_pr_action (the prose path) never returns it.
    assert normalize_pr_action("merge") == "merge"
    assert normalize_pr_action("merge_pr") == "merge"
    assert Proposal(decision="x", pr_action="merge").pr_action == "merge"
    assert Proposal(decision="x", pr_action="leave").pr_action == "leave"


def test_owner_another_round_resets_the_loop_once(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer="Reset it and try another round", **_PR_IDENTITY)
    # Repair B: an effectful ruling needs the exact pinned head.
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _HeadGH("aaa1111")

    out = _apply(runs, questions, gh)

    assert [o.status for o in out] == ["applied"]
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None
    assert after.followup_attempts == 0
    assert after.review_round == 0
    assert after.rounds_granted_by_crew == 0  # the owner's grant isn't counted
    assert after.ruling_applied_action == "another_round"
    assert "Another repair round" in gh.comments[0]
    assert gh.closed == []
    # A second pass does nothing: the escalation is cleared.
    assert _apply(runs, questions, gh) == []


def test_crew_close_closes_the_pr(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED, decision="Close the PR.", pr_action="close", **_PR_IDENTITY
    )
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _HeadGH("aaa1111")

    out = _apply(runs, questions, gh)

    # Repair B round 3 (Dot): GitHub's close has no head condition, so the
    # close is left to the owner with the exact PR named; nothing posted.
    assert out[0].status == "waiting" and out[0].action == "close"
    assert "closing is left to you" in out[0].reason
    assert gh.closed == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None and after.pr_state == "open"
    assert after.escalated_question_id is None
    assert _apply(runs, questions, gh) == []


def test_leave_is_stamped_and_not_repeated(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ANSWERED, answer="leave it, I'll fix it")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH()

    assert _apply(runs, questions, gh)[0].action == "leave"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id == str(q.id)  # the repair loop stays off
    assert after.ruling_applied_question_id == str(q.id)
    assert gh.comments == [] and gh.closed == []
    assert _apply(runs, questions, gh) == []


def test_unclear_owner_answer_is_put_back_to_the_owner(tmp_path: Path) -> None:
    # Repair B round 2: re-asks need a question bound to this PR, as every
    # production escalation is (it carries the PR URL).
    q = _question(QuestionStatus.ANSWERED, answer="what happened here?", **_PR_IDENTITY)
    runs, questions, _rec = _setup(tmp_path, q)

    out = _apply(runs, questions, _GH())

    assert out[0].status == "reasked"
    back = questions.get(q.id)
    assert back is not None
    assert back.status is QuestionStatus.ASKED
    assert back.authority == "owner"
    assert "another round" in (back.recommendation or "")


def test_crew_grants_one_extra_round_then_asks_the_owner(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED,
        decision="Give it one more round.",
        pr_action="another_round",
        **_PR_IDENTITY,
    )
    runs, questions, rec = _setup(tmp_path, q, rounds_granted_by_crew=1)

    out = _apply(runs, questions, _GH())

    assert out[0].status == "reasked"
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ASKED


def test_old_prose_decision_is_read_or_reasked(tmp_path: Path) -> None:
    prose = _question(
        QuestionStatus.DECIDED, decision="Close it; replan next sprint.", **_PR_IDENTITY
    )
    runs, questions, _rec = _setup(tmp_path, prose)
    assert _apply(runs, questions, _GH())[0].action == "close"

    vague = _question(QuestionStatus.DECIDED, decision="Narrow the scope.", **_PR_IDENTITY)
    runs2, questions2, _ = _setup(tmp_path / "b", vague)
    assert _apply(runs2, questions2, _GH())[0].status == "reasked"


def test_waiting_questions_and_dry_runs_change_nothing(tmp_path: Path) -> None:
    q = _question(QuestionStatus.ASKED)
    runs, questions, rec = _setup(tmp_path, q)
    assert _apply(runs, questions, _GH())[0].status == "waiting"

    q2 = _question(QuestionStatus.ANSWERED, answer="close it")
    runs2, questions2, rec2 = _setup(tmp_path / "b", q2)
    gh = _GH()
    assert _apply(runs2, questions2, gh, dry_run=True)[0].status == "applied"
    after = runs2.get(rec2.decision_id)
    assert after is not None and after.pr_state == "open" and gh.closed == []


def test_a_decided_meeting_carries_its_pr_action_onto_the_question() -> None:
    from datetime import timedelta

    from minions.questions.judgment import MeetingResult, apply_result

    q = _question(QuestionStatus.ASKED)
    result = MeetingResult(
        outcome="decided",
        reason="",
        risk="low",
        risk_reason="",
        proposal=Proposal(decision="Close the PR; replan.", pr_action="close", risk="low"),
    )
    apply_result(q, result, now=T0, run_id="r1", owner_deadline=timedelta(days=3))
    assert q.status is QuestionStatus.DECIDED
    assert q.pr_action == "close"


class _HeadGH(_GH):
    def __init__(self, head: str) -> None:
        super().__init__()
        self.head = head

    def get_pull_request(self, number: int) -> Any:
        return SimpleNamespace(head_sha=self.head)


def test_a_ruling_about_an_older_head_is_asked_again(tmp_path: Path) -> None:
    """Beta design rule 5: a ruling is pinned to the head it was asked about.
    The owner pushed a fix after the escalation; "close" must not close it."""
    q = _question(
        QuestionStatus.DECIDED, decision="Close the PR.", pr_action="close", **_PR_IDENTITY
    )
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _HeadGH("bbb2222")

    out = _apply(runs, questions, gh)

    assert out[0].status == "reasked" and "bbb2222"[:7] in out[0].reason
    assert gh.closed == []
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ASKED
    assert "changed after this was decided" in (back.recommendation or "")


def test_a_ruling_at_the_same_head_is_carried_out(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED, decision="Close the PR.", pr_action="close", **_PR_IDENTITY
    )
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _HeadGH("aaa1111")
    # Same head: the ruling is carried out as far as a crew may go. A
    # close is handed to the owner (repair B round 3), never re-asked.
    out = _apply(runs, questions, gh)
    assert out[0].status == "waiting" and "closing is left to you" in out[0].reason
    assert gh.closed == []


def test_the_owner_picking_the_default_hands_the_pr_to_the_po(tmp_path: Path) -> None:
    """Dec 26, twin #120/#121: the owner picked the default ("the Product
    Owner decides at the deadline"), and the sweep asked them again."""
    from minions.questions.rulings import _UNCLEAR, _defers_to_po

    default = (
        "Nothing merges. The PR stays open, the Product Owner decides at the "
        "deadline what to do with it, and you're told."
    )
    q = QuestionRecord(
        project="twin",
        asker_role="crew",
        asker_agent_id="crew@twin",
        target_role="owner",
        question="PR #120 — changes requested again.",
        default_answer=default,
        answer=default,
        status=QuestionStatus.ANSWERED,
    )
    assert _defers_to_po(q)
    q.status = QuestionStatus.ASKED
    q.recommendation = _UNCLEAR  # an earlier sweep put it back to the owner
    assert _defers_to_po(q)
    q.answer = "another round"
    assert not _defers_to_po(q)


def test_make_the_changes_means_another_round() -> None:
    from minions.questions.rulings import parse_pr_action

    assert parse_pr_action("Make the changes then and merge it then") == "another_round"
    assert parse_pr_action("please fix the comments") == "another_round"
    assert parse_pr_action("leave it, I'll fix it") == "leave"


def test_the_default_answer_goes_to_the_po_judgment(tmp_path: Path) -> None:
    default = "Nothing merges. The PO decides at the deadline."
    q = _question(QuestionStatus.ANSWERED, answer=default, default_answer=default, **_PR_IDENTITY)
    # Repair B round 3: handing to the PO needs the escalation's pinned head;
    # round 4: and the PR read now, on a client scoped to its repository,
    # must still be at that head.
    from tests.test_rulings_a3c import _GH as _SCOPED_GH

    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _SCOPED_GH("aaa1111")

    out = _apply(runs, questions, gh)
    assert out[0].status == "waiting"
    after = questions.get(q.id)
    assert after is not None
    assert after.status is QuestionStatus.ASKED and after.authority == "po"
    assert after.decide_at is not None and after.judgment_queued_at is None
    assert gh.comments == [] and gh.closed == []


def test_an_answer_put_back_as_unclear_is_read_again(tmp_path: Path) -> None:
    """Dec 26, AaaG #32: "Make the changes then and merge it then" was put back
    to the owner as unclear before the parser could read it."""
    from minions.questions.rulings import _UNCLEAR, ruling_of

    q = _question(
        QuestionStatus.ASKED,
        answer="Make the changes then and merge it then",
        recommendation=_UNCLEAR,
    )
    assert ruling_of(q) == ("another_round", "owner")
    q.answer = "hmm, not sure"
    assert ruling_of(q) == (None, "")  # still unclear: it waits, no second re-ask


def test_an_owner_instruction_is_another_round_with_their_words(tmp_path: Path) -> None:
    """Dec 26, twin #120: "Security scan is failing so you need to fix that first"."""
    from minions.questions.rulings import parse_owner_answer, parse_pr_action

    words = "Security scan is failing so you need to fix that first"
    assert parse_owner_answer(words) == "another_round"
    assert parse_pr_action(words) is None  # a crew decision doesn't read it so
    assert parse_owner_answer("Closed this one") == "close"
    assert parse_owner_answer("leave it, I'll fix it") == "leave"
    assert parse_owner_answer("looks fine to me") is None

    q = _question(QuestionStatus.ANSWERED, answer=words, **_PR_IDENTITY)
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    out = _apply(runs, questions, _HeadGH("aaa1111"))
    assert out[0].status == "applied" and out[0].action == "another_round"
    after = runs.get(rec.decision_id)
    assert after is not None and after.owner_feedback == words


# ---- clean-sprint-unblock PR-A: merge rulings (D-A) ----------------------------


class _MergeGH(_HeadGH):
    """A GitHub fake that records any direct merge-path write, so a test
    can prove the ruling itself never merges, approves or marks ready."""

    def __init__(self, head: str) -> None:
        super().__init__(head)
        self.merged: list[int] = []
        self.readied: list[int] = []

    def merge_pull_request(self, *, number: int, **kw: Any) -> bool:
        self.merged.append(number)
        return True

    def mark_pull_request_ready(self, *, number: int) -> None:
        self.readied.append(number)


def _merge_settings(merge: str = "crew_low_medium", consent: bool = True) -> Any:
    from minions.settings.model import Consent, Permissions, ProjectSettings

    return ProjectSettings(
        permissions=Permissions(
            merge=merge,  # type: ignore[arg-type]
            consent=Consent.granted(T0) if consent else None,
        )
    )


def _merge_question(**kw: Any) -> QuestionRecord:
    # PR-A3: a merge ruling binds to the question's canonical PR identity
    # (repo + number across its stored facts) — the fixture question is
    # bound to the record's PR, duetclaude/wordtally#5.
    url = "https://github.com/duetclaude/wordtally/pull/5"
    fields: dict[str, Any] = {
        "decision": "Merge the PR as it is",
        "pr_action": "merge",
        "risk": "low",
        "related_pr_url": url,
        "related_pr_repo": "duetclaude/wordtally",
        "related_pr_number": 5,
        "blocks": f"pr:{url}",
    }
    fields.update(kw)
    return _question(QuestionStatus.DECIDED, **fields)


def test_prose_merge_decision_produces_no_merge_ruling(tmp_path: Path) -> None:
    """Dot's probe 1, prose half: "Merge the PR as it is" as decision text
    with no typed action is not a merge ruling (D-A1)."""
    from minions.questions.rulings import parse_pr_action, ruling_of

    assert parse_pr_action("Merge the PR as it is") is None
    q = _question(QuestionStatus.DECIDED, decision="Merge the PR as it is")
    assert ruling_of(q) == (None, "crew")

    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("aaa1111")
    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())
    assert out[0].action != "merge" and gh.merged == []


def test_typed_merge_ruling_applies_and_routes_without_merging(tmp_path: Path) -> None:
    """Dot's probe 1, typed half + D-A3: scoped PR, ruled head, consent
    covering the risk → applied; counters and the crew-round count are
    unchanged (the cap does not block a merge either: the record already
    spent its crew round), and the PR is routed to the review/gate path
    with no direct GitHub merge from the ruling."""
    from minions.questions.rulings import ruling_of

    q = _merge_question()
    assert ruling_of(q) == ("merge", "crew")
    runs, questions, rec = _setup(
        tmp_path, q, escalated_at_head="aaa1111", rounds_granted_by_crew=1,
        owner_must_merge=True, merge_blocked_reason="escalated",
        owner_must_merge_escalation_id=str(q.id),  # PR-A3: escalation-owned hold
    )  # fmt: skip
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    assert [o.status for o in out] == ["applied"] and out[0].action == "merge"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None and after.escalated_at_head is None
    assert after.repair_lease_holder is None
    assert after.followup_attempts == 2 and after.review_round == 3  # NOT reset
    assert after.rounds_granted_by_crew == 1  # NOT spent by a merge ruling
    assert after.ruling_applied_action == "merge"
    # Routed, not merged: back into the exact-head review entry of the
    # crew-merge path, the owner-merge hold lifted, and the only GitHub
    # write is the comment the other actions also post.
    assert after.review_status == "not_started" and after.owner_must_merge is False
    assert gh.merged == [] and gh.readied == [] and gh.closed == []
    assert "Merge ruling applied" in gh.comments[0]
    assert _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings()) == []


def test_merge_ruling_after_the_head_moved_is_reasked(tmp_path: Path) -> None:
    q = _merge_question()
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("bbb2222")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    assert out[0].status == "reasked" and out[0].action == "merge"
    assert gh.merged == []
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.ASKED


@pytest.mark.parametrize(
    "settings_for",
    [
        lambda _r, _q: _merge_settings(merge="crew_low"),  # medium risk is above the cap
        lambda _r, _q: _merge_settings(consent=False),  # no active consent
        lambda _r, _q: None,  # no saved settings
    ],
)
def test_merge_ruling_the_consent_does_not_cover_is_left_to_the_owner(
    tmp_path: Path, settings_for: Any
) -> None:
    """D-A6 (Amendment 1 / A2) consent failure: the merge is not applied
    and no re-ask is filed — but the escalation IS cleared (D-A3 set +
    ruling stamp), so the PR is not stranded and falls back to the
    owner's ordinary merge_pr ask. Counters and the crew-round count
    are untouched, and the PR is not routed (review_status /
    owner_must_merge unchanged)."""
    q = _merge_question(risk="medium")
    runs, questions, rec = _setup(
        tmp_path, q, escalated_at_head="aaa1111",
        repair_lease_holder="fix_decision", rounds_granted_by_crew=1,
        owner_must_merge=True, review_status="crew_approved",
    )  # fmt: skip
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=settings_for)

    assert out[0].status == "waiting" and out[0].action == "merge"
    assert out[0].reason == "consent does not cover merge at medium"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None  # cleared, not stranded
    assert after.escalated_at_head is None
    # Repair B round 3: a lease this ruling cannot prove it owns stays.
    assert after.repair_lease_holder == "fix_decision"
    assert after.ruling_applied_question_id == str(q.id)  # the ruling stamp
    assert after.ruling_applied_action == "merge"
    assert after.followup_attempts == 2 and after.review_round == 3  # NOT reset
    assert after.rounds_granted_by_crew == 1  # NOT spent
    assert after.review_status == "crew_approved" and after.owner_must_merge is True
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # never re-asked
    assert gh.merged == [] and gh.comments == []


def test_merge_ruling_with_unreadable_settings_is_not_applied(tmp_path: Path) -> None:
    def boom(_r: Any, _q: Any) -> Any:
        raise RuntimeError("settings store down")

    q = _merge_question()
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=boom)

    assert out[0].status == "waiting" and out[0].action == "merge"
    assert out[0].reason == "consent does not cover merge at low"
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id is None  # cleared (D-A6)
    assert after.followup_attempts == 2 and after.review_round == 3
    assert gh.merged == []


def test_consent_revoked_after_a_merge_ruling_files_one_merge_ask(
    tmp_path: Path,
) -> None:
    """D-A6 acceptance (Amendment 1 / A2): consent revoked after a
    DECIDED merge ruling → the apply pass clears the escalation with
    counters/rounds untouched and a waiting outcome carrying the
    consent reason; the ordinary merge-ask entry then files exactly
    ONE live ``merge_pr`` ask for that PR+head, and no re-ask question
    was created."""
    from types import SimpleNamespace

    from minions.models.question import LIVE_STATUSES
    from minions.questions.merge_ask import MERGE_ASK, ensure_merge_ask

    q = _merge_question(risk="medium")
    runs, questions, rec = _setup(
        tmp_path, q, escalated_at_head="aaa1111",
        repair_lease_holder="fix_decision", rounds_granted_by_crew=1,
    )  # fmt: skip
    gh = _MergeGH("aaa1111")

    # Consent revoked: the saved settings carry no active consent.
    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings(consent=False))

    assert out[0].status == "waiting" and out[0].action == "merge"
    assert out[0].reason == "consent does not cover merge at medium"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None and after.escalated_at_head is None
    assert after.repair_lease_holder == "fix_decision"  # repair B round 3: kept
    assert after.followup_attempts == 2 and after.review_round == 3  # NOT reset
    assert after.rounds_granted_by_crew == 1  # NOT spent
    assert gh.merged == [] and gh.comments == []

    # The ordinary path (the merge-ask entry the review pass uses)
    # now files the ask — twice called, one live ask, idempotent.
    pr = SimpleNamespace(head_sha="aaa1111", title="Fix the tally")
    first = ensure_merge_ask(after, pr, store=questions, now=T0)
    again = ensure_merge_ask(after, pr, store=questions, now=T0)
    assert first is not None and again is not None and again.id == first.id

    live_asks = [
        x
        for x in questions.list_all()
        if x.kind == MERGE_ASK and x.related_pr_url == after.pr_url and x.status in LIVE_STATUSES
    ]
    assert len(live_asks) == 1
    assert live_asks[0].context == "merge-ready:aaa1111"
    # No re-ask: the only questions are the DECIDED ruling question and
    # the one merge ask; the ruling question was never put back to ASKED.
    assert len(questions.list_all()) == 2
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED


def test_merge_ruling_scoped_to_another_pr_is_reasked(tmp_path: Path) -> None:
    url9 = "https://github.com/duetclaude/wordtally/pull/9"
    q = _merge_question(related_pr_number=9, related_pr_url=url9, blocks=f"pr:{url9}")
    runs, questions, _rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    # Repair B round 2 (Dot): a question naming another PR may be that
    # PR's own valid ruling, so it is denied here and left untouched.
    assert out[0].status == "waiting" and gh.merged == []
    assert "#9" in out[0].reason
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED


# ---- clean-sprint-unblock PR-A3: canonical scope + hold provenance ------------


def test_merge_ruling_for_another_repo_same_number_is_denied(tmp_path: Path) -> None:
    """PR-A3 (Dot's re-probe): number-only scope routed another repo's
    ruling onto the local PR #5. The canonical identity includes the
    repo: other/repo#5 does not apply to duetclaude/wordtally#5, and the
    denial names both repos."""
    url = "https://github.com/other/repo/pull/5"
    q = _merge_question(related_pr_url=url, related_pr_repo="other/repo", blocks=f"pr:{url}")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    assert out[0].status == "waiting" and out[0].action == "merge" and gh.merged == []
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)  # not applied
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # untouched
    assert "other/repo" in out[0].reason and "duetclaude/wordtally" in out[0].reason


def test_merge_ruling_with_contradictory_pr_identity_is_denied(tmp_path: Path) -> None:
    """PR-A3: the stored fields disagree (parsed number 5, URL number 9):
    denied at apply with the contradiction named — never silently
    resolved by picking one field."""
    q = _merge_question(
        related_pr_url="https://github.com/duetclaude/wordtally/pull/9",
        blocks="pr:https://github.com/duetclaude/wordtally/pull/9",
    )
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    assert out[0].status == "waiting" and gh.merged == []
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # untouched
    assert "#5" in out[0].reason and "#9" in out[0].reason


def test_merge_ruling_with_no_pr_scope_does_not_apply_or_loop(tmp_path: Path) -> None:
    """PR-A3: absent scope (no PR identity on the question) → the merge
    ruling does NOT apply. Like the consent denial it clears the
    escalation without routing and falls back to the owner's ordinary
    path — no re-ask, so it cannot loop on every sweep."""
    q = _merge_question(
        related_pr_url=None, related_pr_repo=None, related_pr_number=None, blocks=None
    )
    runs, questions, rec = _setup(
        tmp_path, q, escalated_at_head="aaa1111",
        owner_must_merge=True, review_status="crew_approved",
    )  # fmt: skip
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    assert out[0].status == "waiting" and out[0].action == "merge"
    assert "no PR" in out[0].reason and gh.merged == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None  # cleared, not stranded
    assert after.ruling_applied_question_id == str(q.id)
    assert after.followup_attempts == 2 and after.review_round == 3  # NOT reset
    assert after.review_status == "crew_approved" and after.owner_must_merge is True  # NOT routed
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # never re-asked
    assert _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings()) == []


def test_routed_merge_preserves_an_independent_owner_hold(tmp_path: Path) -> None:
    """PR-A3 pin: a valid bound typed merge routes (escalation cleared,
    review re-entered) but an independent owner hold — set for an
    uncertain merge outcome, with no escalation provenance — and its
    reason SURVIVE, as does another holder's repair lease."""
    q = _merge_question()
    runs, questions, rec = _setup(
        tmp_path, q, escalated_at_head="aaa1111",
        owner_must_merge=True,
        merge_blocked_reason="merge response lost; outcome unproven",
        repair_lease_holder="another-holder",
    )  # fmt: skip
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings())

    assert [o.status for o in out] == ["applied"] and out[0].action == "merge"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id is None and after.review_status == "not_started"
    assert after.owner_must_merge is True
    assert after.merge_blocked_reason == "merge response lost; outcome unproven"
    assert after.repair_lease_holder == "another-holder"
    assert gh.merged == []


def test_consent_cleared_pr_not_merge_ready_names_the_failed_prerequisite(
    tmp_path: Path,
) -> None:
    """PR-A3 Fix 4: after a consent denial clears the escalation, the
    ordinary merge-ask surface on a PR that is NOT independently
    merge-ready files no misleading "ready" ask and records the precise
    failed prerequisite on the run record."""
    from types import SimpleNamespace

    from minions.autonomy.gates import Gate
    from minions.questions.merge_ask import MERGE_ASK, surface_merge_ask

    q = _merge_question(risk="medium")
    runs, questions, rec = _setup(tmp_path, q, escalated_at_head="aaa1111")
    gh = _MergeGH("aaa1111")
    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings(consent=False))
    assert out[0].status == "waiting"  # consent-cleared, ordinary path owns it

    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id is None
    verdict = SimpleNamespace(
        gates=[
            Gate("ci", False, "checks failing"),
            Gate("reviewers_on_sha", True, "ok"),
            Gate("secret_scan", True, "ok"),
        ]
    )
    pr = SimpleNamespace(head_sha="aaa1111", title="Fix the tally")
    assert surface_merge_ask(after, pr, verdict, store=questions, now=T0) is None
    assert after.merge_blocked_reason is not None
    assert "ci" in after.merge_blocked_reason and "checks failing" in after.merge_blocked_reason
    assert [x for x in questions.list_all() if x.kind == MERGE_ASK] == []
