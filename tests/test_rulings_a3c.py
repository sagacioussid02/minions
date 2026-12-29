"""PR-A3c: Dot's post-#746 retest probes (comment 8159303541 /
Tasklane soul-task comment 124), as acceptance tests.

1. A CLOSE (or another_round) whose question carries NO PR identity at
   all must not close / re-round the run's PR: complete binding is
   required for every effectful action, not only merge.
2. The head check must use the ONE validated scoped client: a validated
   client at a moved head + a second client at the old pinned head must
   not let a close proceed (no second client is ever opened).
3. An unreadable head (get_pull_request raising) is NOT "not moved":
   a scoped close with a pinned head holds unverified, no side effect.
4. Decision identity: a typed merge whose question's explicit
   related_decision_id disagrees with the run's decision is denied
   before any delegation / re-ask / routing / hold-clearing; a matching
   related_decision_id routes normally (both-ways guard).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from minions.crews.engineer_runs_store import EngineerRunRecord, EngineerRunStore
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.rulings import apply_pr_rulings
from minions.questions.store import QuestionStore

T0 = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
TENANT = "9d24dd7e-0000-4000-8000-000000000001"
URL = "https://github.com/duetclaude/wordtally/pull/5"


class _GH:
    def __init__(self, head: str, repo: str | None = "duetclaude/wordtally") -> None:
        self.head = head
        self.repo = repo
        self.comments: list[str] = []
        self.closed: list[int] = []
        self.merged: list[int] = []
        self.raise_on_head = False

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def close_pull_request(self, *, number: int) -> None:
        self.closed.append(number)

    def get_pull_request(self, number: int) -> Any:
        if self.raise_on_head:
            raise RuntimeError("github unreadable")
        return SimpleNamespace(head_sha=self.head)

    def merge_pull_request(self, *, number: int, **kw: Any) -> bool:
        self.merged.append(number)
        return True


def _manifest(repo: str = "duetclaude/wordtally") -> Any:
    return SimpleNamespace(name="wordtally", source=SimpleNamespace(repo=repo))


def _merge_settings() -> Any:
    from minions.settings.model import Consent, Permissions, ProjectSettings

    return ProjectSettings(
        permissions=Permissions(
            merge="crew_low_medium",  # type: ignore[arg-type]
            consent=Consent.granted(T0),
        )
    )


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
    fields: dict[str, Any] = {
        "project": "wordtally",
        "asker_role": "fix_decision",
        "asker_agent_id": "fix_decision@wordtally",
        "target_role": "operator",
        "question": "PR #5 used its repair attempts.",
        "status": status,
    }
    fields.update(kw)
    return _settled(QuestionRecord(**fields), kw)


def _scoped_question(action: str, **kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "decision": f"{action} the PR.",
        "pr_action": action,
        "risk": "low",
        "related_pr_url": URL,
        "related_pr_repo": "duetclaude/wordtally",
        "related_pr_number": 5,
        "blocks": f"pr:{URL}",
    }
    fields.update(kw)
    return _question(QuestionStatus.DECIDED, **fields)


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
        "pr_url": URL,
        "pr_number": 5,
        "pr_state": "open",
        "followup_attempts": 2,
        "review_round": 3,
        "escalated_question_id": str(question.id),
        "escalated_at_head": "aaa1111",
    }
    fields.update(rec)
    record = EngineerRunRecord(**fields)
    runs.update(record)
    return runs, questions, record


def _apply(
    runs: EngineerRunStore,
    questions: QuestionStore,
    open_github: Any,
) -> list[Any]:
    return apply_pr_rulings(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": _manifest()},
        questions_store=questions,
        engineer_runs_store=runs,
        open_github=open_github,
        now=T0,
        settings_for=lambda _r, _q: _merge_settings(),
    )


# ---- probe 1: no PR identity at all ---------------------------------------------


def test_close_with_no_pr_identity_does_not_close(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED,
        decision="Close the PR.",
        pr_action="close",
        related_pr_url=None,
        related_pr_repo=None,
        related_pr_number=None,
        blocks=None,
    )
    runs, questions, rec = _setup(tmp_path, q, owner_must_merge=True)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and gh.comments == []
    assert out[0].status != "applied"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.pr_state == "open"
    assert after.owner_must_merge is True  # hold not lifted
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert len(own) == 1 and own[0].result in ("denied", "waiting")


def test_another_round_with_no_pr_identity_does_not_reround(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED,
        decision="Another round.",
        pr_action="another_round",
        related_pr_url=None,
        related_pr_repo=None,
        related_pr_number=None,
        blocks=None,
    )
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.comments == []
    assert out[0].status != "applied"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.followup_attempts == 2 and after.review_round == 3  # NOT reset
    assert after.rounds_granted_by_crew == 0


# ---- probe 2: second client in the head check -----------------------------------


def test_head_check_uses_only_the_validated_scoped_client(tmp_path: Path) -> None:
    q = _scoped_question("close")
    runs, questions, rec = _setup(tmp_path, q)
    validated = _GH("bbb2222")  # moved head, seen by the validated client
    second = _GH("aaa1111")  # old pinned head, a second open would read this
    clients = [validated, second]
    opens: list[int] = []

    def open_github(_m: Any) -> _GH:
        opens.append(1)
        return clients[min(len(opens) - 1, 1)]

    out = _apply(runs, questions, open_github)

    assert validated.closed == [] and second.closed == []
    assert out[0].status != "applied"  # moved head on the validated client: re-asked
    after = runs.get(rec.decision_id)
    assert after is not None and after.pr_state == "open"
    assert len(opens) == 1  # never a second client


# ---- probe 3: unreadable head is not "not moved" --------------------------------


def test_close_with_unreadable_head_holds_unverified(tmp_path: Path) -> None:
    q = _scoped_question("close")
    runs, questions, rec = _setup(tmp_path, q, owner_must_merge=True)
    gh = _GH("aaa1111")
    gh.raise_on_head = True

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.closed == [] and gh.comments == []
    assert out[0].status == "waiting"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.pr_state == "open"
    assert after.owner_must_merge is True  # hold not lifted
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert len(own) == 1 and own[0].result in ("denied", "waiting")


def test_another_round_with_unreadable_head_holds_unverified(tmp_path: Path) -> None:
    q = _scoped_question("another_round")
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")
    gh.raise_on_head = True

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.comments == []
    assert out[0].status == "waiting"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.followup_attempts == 2 and after.review_round == 3  # NOT reset


# ---- probe 4: decision identity ---------------------------------------------------


def test_merge_with_mismatched_related_decision_is_denied(tmp_path: Path) -> None:
    q = _scoped_question("merge")
    runs, questions, rec = _setup(
        tmp_path,
        q,
        owner_must_merge=True,
        merge_blocked_reason="escalated",
        review_status="crew_approved",
    )
    rec2 = runs.get(rec.decision_id)
    assert rec2 is not None
    rec2.owner_must_merge_escalation_id = str(q.id)
    runs.update(rec2)
    # Stamp the mismatched decision AFTER setup so it disagrees with the run.
    q2 = questions.get(q.id)
    assert q2 is not None
    q2.related_decision_id = uuid4()
    questions.save(q2)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert gh.merged == [] and gh.comments == []
    assert out[0].status != "applied"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.review_status == "crew_approved"  # NOT routed
    assert after.owner_must_merge is True  # escalation-owned hold NOT lifted
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert len(own) == 1 and own[0].result == "denied"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # never re-asked


def test_merge_with_matching_related_decision_routes(tmp_path: Path) -> None:
    """Both-ways guard: a related_decision_id that DOES match the run
    routes exactly as before."""
    q = _scoped_question("merge")
    runs, questions, rec = _setup(tmp_path, q, review_status="crew_approved")
    q2 = questions.get(q.id)
    assert q2 is not None
    from uuid import UUID

    q2.related_decision_id = UUID(rec.decision_id)
    # The decision is part of what was settled (repair B round 2).
    from minions.questions.view import capture_approval_revision

    capture_approval_revision(q2)
    questions.save(q2)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, lambda _m: gh)

    assert [o.status for o in out] == ["applied"] and out[0].action == "merge"
    after = runs.get(rec.decision_id)
    assert after is not None and after.review_status == "not_started"  # routed
