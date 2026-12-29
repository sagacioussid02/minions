"""PR-A3b residuals: Dot's comment-107 retest probes, as acceptance tests.

1. Scope validation runs for EVERY effectful action, not only merge:
   a decided typed CLOSE ruling scoped to another repo must not close
   this run's PR, and a merge ruling from a DIFFERENT project with the
   same PR identity must not route or lift the escalation-owned hold.
2. One scoped client, verified: a GitHub client whose repo is
   explicitly unknown (repo attribute present but None) holds the
   ruling unverified — nothing routes, no hold lifts.
3. Append-only per-question receipts: a consent-denied q1 receipt
   survives a later q2 application on the same run; the lead record
   for q1 still reads denied at q1's head, and q2's routed merge is
   shown as routed, never as a verified merge.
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
from minions.sprint_audit.lead import lead_decision_for_ruling

T0 = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
TENANT = "9d24dd7e-0000-4000-8000-000000000001"
URL = "https://github.com/duetclaude/wordtally/pull/5"
OTHER_URL = "https://github.com/other/repo/pull/5"


class _GH:
    def __init__(self, head: str, repo: str | None = "duetclaude/wordtally") -> None:
        self.head = head
        self.repo = repo
        self.comments: list[str] = []
        self.closed: list[int] = []
        self.merged: list[int] = []

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)

    def close_pull_request(self, *, number: int) -> None:
        self.closed.append(number)

    def get_pull_request(self, number: int) -> Any:
        return SimpleNamespace(head_sha=self.head)

    def merge_pull_request(self, *, number: int, **kw: Any) -> bool:
        self.merged.append(number)
        return True


def _manifest(repo: str = "duetclaude/wordtally") -> Any:
    return SimpleNamespace(name="wordtally", source=SimpleNamespace(repo=repo))


def _merge_settings(consent: bool = True) -> Any:
    from minions.settings.model import Consent, Permissions, ProjectSettings

    return ProjectSettings(
        permissions=Permissions(
            merge="crew_low_medium",  # type: ignore[arg-type]
            consent=Consent.granted(T0) if consent else None,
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


def _merge_question(**kw: Any) -> QuestionRecord:
    fields: dict[str, Any] = {
        "decision": "Merge the PR as it is",
        "pr_action": "merge",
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
    gh: _GH,
    *,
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
        settings_for=settings_for or (lambda _r, _q: _merge_settings()),
    )


# ---- probe 1a: close scoped to another repo ------------------------------------


def test_close_ruling_scoped_to_another_repo_does_not_close(tmp_path: Path) -> None:
    """Dot probe 1: a decided typed close scoped to other/repo#5,
    attached to a run in duetclaude/wordtally#5, must NOT invoke
    close_pull_request on this run's client and must not stamp applied."""
    q = _question(
        QuestionStatus.DECIDED,
        decision="Close the PR.",
        pr_action="close",
        related_pr_url=OTHER_URL,
        related_pr_repo="other/repo",
        related_pr_number=5,
        blocks=f"pr:{OTHER_URL}",
    )
    runs, questions, rec = _setup(tmp_path, q)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, gh)

    assert gh.closed == [] and gh.comments == []
    assert out[0].status != "applied"
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.pr_state == "open"  # NOT closed
    assert after.escalated_question_id == str(q.id)  # re-asked, not applied
    assert after.ruling_applied_question_id is None


# ---- probe 1b: different project, same PR ---------------------------------------


def test_merge_ruling_from_a_different_project_does_not_route(tmp_path: Path) -> None:
    """Dot probe 1 (cont.): a full merge question with a DIFFERENT
    project but the same PR identity must not route and must not lift
    the escalation-owned hold."""
    q = _merge_question(project="otherproj")
    runs, questions, rec = _setup(
        tmp_path,
        q,
        owner_must_merge=True,
        merge_blocked_reason="escalated",
        owner_must_merge_escalation_id=None,
    )
    # Stamp the escalation-owned hold marker for THIS question, as the
    # real escalation would — routing would lift exactly this hold.
    rec2 = runs.get(rec.decision_id)
    assert rec2 is not None
    rec2.owner_must_merge_escalation_id = str(q.id)
    runs.update(rec2)
    gh = _GH("aaa1111")

    out = _apply(runs, questions, gh)

    assert out[0].status != "applied"
    assert gh.merged == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_question_id == str(q.id)  # not routed
    assert after.owner_must_merge is True  # hold NOT lifted
    assert after.review_status != "not_started" or after.escalated_question_id is not None


# ---- probe 2: unknown-repo client ------------------------------------------------


def test_unknown_repo_client_holds_the_ruling_unverified(tmp_path: Path) -> None:
    """Dot probe 2: a GitHub client whose repo is unknown (attribute
    present, value None) must not route a merge ruling or lift the
    escalation-owned hold; the ruling is held with a denied receipt."""
    q = _merge_question()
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
    gh = _GH("aaa1111", repo=None)

    out = _apply(runs, questions, gh)

    assert out[0].status == "waiting"
    assert gh.merged == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.review_status == "crew_approved"  # NOT routed
    assert after.owner_must_merge is True  # hold NOT lifted
    assert after.escalated_question_id is None  # cleared without routing, not stranded
    own = [r for r in after.ruling_receipts if r.question_id == str(q.id)]
    assert len(own) == 1 and own[0].result == "denied"


# ---- probe 3: append-only receipts ------------------------------------------------


def test_q1_denied_receipt_survives_q2_application(tmp_path: Path) -> None:
    """Dot probe 3: q1 consent-denied at aaa1111 stamps a denied
    receipt; applying q2 at bbb2222 must APPEND, never overwrite —
    the lead record for q1 still reads denied at aaa1111 (not
    waiting), and q2's routed merge reads routed, not verified-merged."""
    q1 = _merge_question()
    runs, questions, rec = _setup(tmp_path, q1)
    gh1 = _GH("aaa1111")

    out1 = _apply(runs, questions, gh1, settings_for=lambda _r, _q: _merge_settings(consent=False))
    assert out1[0].status == "waiting"

    # A later escalation on the same run: q2, decided merge, new head.
    q2 = _merge_question()
    questions.save(q2)
    after1 = runs.get(rec.decision_id)
    assert after1 is not None
    after1.escalated_question_id = str(q2.id)
    after1.escalated_at_head = "bbb2222"
    runs.update(after1)

    gh2 = _GH("bbb2222")
    out2 = _apply(runs, questions, gh2)
    assert [o.status for o in out2] == ["applied"] and out2[0].action == "merge"

    # Restart: reload from the store file before reading the lead record.
    runs2 = EngineerRunStore(tmp_path / "runs.json")
    reloaded = runs2.get(rec.decision_id)
    assert reloaded is not None
    by_q = {r.question_id: r for r in reloaded.ruling_receipts}
    assert by_q[str(q1.id)].result == "denied" and by_q[str(q1.id)].head == "aaa1111"
    assert by_q[str(q2.id)].result == "routed" and by_q[str(q2.id)].head == "bbb2222"

    d1 = lead_decision_for_ruling(question=q1, run=reloaded)
    assert d1.object["outcome"] == "denied"  # never "waiting", never "applied"
    assert d1.object["head"] == "aaa1111"
    assert "applied_action" not in d1.object

    d2 = lead_decision_for_ruling(question=q2, run=reloaded)
    assert d2.object["outcome"] == "applied"
    assert d2.object["head"] == "bbb2222"
    assert d2.object["receipt_result"] == "routed"
    assert d2.object["merge_verified"] is False  # routed != verified merge
