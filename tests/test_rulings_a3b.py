"""PR-A3b: Dot's #716 retest residuals.

(a) Hold provenance: an escalation marker setter must never relabel a
pre-existing independent ``owner_must_merge`` hold, in either ordering,
and the provenance must survive a reload from the store.
(b) Scope completeness: a merge ruling routes only on a FULL,
consistent canonical repo+number across question, run record, manifest
and current client — partial and disagreeing identities are denied.
(c) Application receipt: ``apply_pr_rulings`` persists an immutable
receipt (question, action, head, result) BEFORE clearing the
escalation fields, and ``lead_decision_for_ruling`` reads it — a
denied receipt never promotes to applied after a later escalation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    mark_independent_hold,
)
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.rulings import apply_pr_rulings
from minions.questions.store import QuestionStore
from minions.scheduled.fix_decision import _escalate as fix_escalate
from minions.sprint_audit.lead import lead_decision_for_ruling

T0 = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
TENANT = "9d24dd7e-0000-4000-8000-000000000001"
URL = "https://github.com/duetclaude/wordtally/pull/5"
INDEPENDENT_REASON = "merge response lost; outcome unproven"


class _MergeGH:
    def __init__(self, head: str, repo: str | None = "duetclaude/wordtally") -> None:
        self.head = head
        self.repo = repo
        self.comments: list[str] = []
        self.closed: list[int] = []
        self.merged: list[int] = []

    def __enter__(self) -> _MergeGH:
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
    gh: _MergeGH,
    *,
    settings_for: Any = None,
    manifest: Any = None,
) -> list[Any]:
    return apply_pr_rulings(
        tenant_id=TENANT,
        records=runs.list_all(),
        manifests_by_name={"wordtally": manifest or _manifest()},
        questions_store=questions,
        engineer_runs_store=runs,
        open_github=lambda _m: gh,  # type: ignore[arg-type,return-value]
        now=T0,
        settings_for=settings_for or (lambda _r, _q: _merge_settings()),
    )


def _escalate_via_fix_decision(
    tmp_path: Path, record: EngineerRunRecord, runs: EngineerRunStore
) -> tuple[QuestionStore, QuestionRecord]:
    """Run the REAL fix_decision._escalate over ``record`` and settle
    its question as a consent-covered typed merge ruling."""
    questions = QuestionStore(tmp_path / "q.json")
    qid = fix_escalate(
        record=record,
        cap="2 repair attempts (cap 2)",
        github=None,
        questions_store=questions,
        notifier=None,
        dry_run=False,
    )
    assert qid is not None and record.escalated_question_id == qid
    runs.update(record)
    q = questions.get(qid)  # type: ignore[arg-type]
    assert q is not None
    q.status = QuestionStatus.DECIDED
    q.decision = "Merge the PR as it is"
    q.pr_action = "merge"
    q.risk = "low"
    # As the real decide path does, freeze the approval revision at settle.
    from minions.questions.view import capture_approval_revision

    capture_approval_revision(q)
    questions.save(q)
    record.escalated_at_head = "aaa1111"
    runs.update(record)
    return questions, q


def _bare_record(tmp_path: Path, **rec: Any) -> tuple[EngineerRunStore, EngineerRunRecord]:
    runs = EngineerRunStore(tmp_path / "runs.json")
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
    }
    fields.update(rec)
    record = EngineerRunRecord(**fields)
    runs.update(record)
    return runs, record


# ---- (a) hold provenance -------------------------------------------------------


def test_independent_hold_then_escalation_is_never_relabeled(tmp_path: Path) -> None:
    """Dot's P0 ordering: the independent hold ("merge response lost;
    outcome unproven") stands FIRST; the real _escalate must not stamp
    its marker over it, and a routed merge ruling must not clear it."""
    runs, record = _bare_record(
        tmp_path, owner_must_merge=True, merge_blocked_reason=INDEPENDENT_REASON
    )
    questions, q = _escalate_via_fix_decision(tmp_path, record, runs)

    after_esc = runs.get(record.decision_id)
    assert after_esc is not None
    assert after_esc.owner_must_merge_escalation_id is None  # NOT relabeled
    assert after_esc.owner_must_merge is True

    gh = _MergeGH("aaa1111")
    out = _apply(runs, questions, gh)
    assert [o.status for o in out] == ["applied"] and out[0].action == "merge"
    after = runs.get(record.decision_id)
    assert after is not None
    assert after.escalated_question_id is None  # the ruling routed
    assert after.review_status == "not_started"
    assert after.owner_must_merge is True  # the independent hold SURVIVES
    assert after.merge_blocked_reason == INDEPENDENT_REASON
    assert gh.merged == []


def test_escalation_then_independent_hold_survives_a_routed_ruling(tmp_path: Path) -> None:
    """The opposite ordering: the escalation stamps its marker first,
    then an independent setter takes the hold — the marker is cleared,
    the independent provenance stands, and the ruling cannot clear it."""
    runs, record = _bare_record(tmp_path)
    questions, _q = _escalate_via_fix_decision(tmp_path, record, runs)

    after_esc = runs.get(record.decision_id)
    assert after_esc is not None
    assert after_esc.owner_must_merge_escalation_id == str(_q.id)  # escalation-owned

    mark_independent_hold(after_esc, INDEPENDENT_REASON)
    runs.update(after_esc)
    held = runs.get(record.decision_id)
    assert held is not None
    assert held.owner_must_merge_escalation_id is None
    assert held.owner_must_merge_independent is True

    gh = _MergeGH("aaa1111")
    out = _apply(runs, questions, gh)
    assert [o.status for o in out] == ["applied"]
    after = runs.get(record.decision_id)
    assert after is not None
    assert after.owner_must_merge is True
    assert after.merge_blocked_reason == INDEPENDENT_REASON


def test_independent_hold_provenance_survives_restart(tmp_path: Path) -> None:
    """Persistence: the record is reloaded from the store (a restart)
    between the independent hold + escalation and the ruling; the
    pre-existing hold still survives the routed ruling."""
    runs, record = _bare_record(
        tmp_path, owner_must_merge=True, merge_blocked_reason=INDEPENDENT_REASON
    )
    questions, _q = _escalate_via_fix_decision(tmp_path, record, runs)

    # Restart: a fresh store over the same file, records re-validated.
    runs2 = EngineerRunStore(tmp_path / "runs.json")
    reloaded = runs2.list_all()
    assert len(reloaded) == 1
    assert reloaded[0].owner_must_merge is True
    assert reloaded[0].owner_must_merge_escalation_id is None
    round_tripped = EngineerRunRecord.model_validate(reloaded[0].model_dump(mode="json"))
    assert round_tripped.merge_blocked_reason == INDEPENDENT_REASON

    gh = _MergeGH("aaa1111")
    out = _apply(runs2, questions, gh)
    assert [o.status for o in out] == ["applied"]
    after = runs2.get(record.decision_id)
    assert after is not None and after.owner_must_merge is True
    assert after.merge_blocked_reason == INDEPENDENT_REASON


def test_escalation_owned_hold_is_cleared_by_a_routed_ruling(tmp_path: Path) -> None:
    """No regression: a hold the escalation itself owns (marker stamped
    at its creation, no independent provenance) IS cleared on routing."""
    q = _merge_question()
    runs, questions, rec = _setup(
        tmp_path,
        q,
        owner_must_merge=True,
        merge_blocked_reason="escalated",
        owner_must_merge_escalation_id=str(q.id),
    )
    gh = _MergeGH("aaa1111")
    out = _apply(runs, questions, gh)
    assert [o.status for o in out] == ["applied"]
    after = runs.get(rec.decision_id)
    assert after is not None and after.owner_must_merge is False
    assert after.owner_must_merge_escalation_id is None


# ---- (b) scope completeness ------------------------------------------------------


def test_number_only_question_is_denied_not_routed(tmp_path: Path) -> None:
    """Dot's P0: related_pr_number=5 with no repo/URL/blocks is a
    partial identity — denied (waiting, cleared without routing, a
    waiting receipt), never routed on the number alone."""
    q = _merge_question(related_pr_repo=None, related_pr_url=None, blocks=None)
    assert q.related_pr_number == 5
    runs, questions, rec = _setup(tmp_path, q, owner_must_merge=True, review_status="crew_approved")
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh)

    assert out[0].status == "waiting" and out[0].action == "merge"
    assert gh.merged == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.review_status == "crew_approved"  # NOT routed
    assert after.owner_must_merge is True
    assert after.escalated_question_id is None  # cleared, not stranded
    assert after.ruling_receipt_question_id == str(q.id)
    assert after.ruling_receipt_result == "waiting"


def test_manifest_repo_contradicting_run_url_is_denied(tmp_path: Path) -> None:
    """Dot's P0: manifest duetclaude/wordtally vs the run record's own
    PR URL other/repo#5 — the manifest must not silently win; the
    contradiction is denied naming both repos, nothing routes."""
    q = _merge_question()
    runs, questions, rec = _setup(tmp_path, q, pr_url="https://github.com/other/repo/pull/5")
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh)

    assert out[0].status == "waiting" and gh.merged == []
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)  # not applied
    # Repair B round 2: a denied receipt, never an applied or routed one.
    assert after.ruling_receipt_result == "denied"
    back = questions.get(q.id)
    assert back is not None and back.status is QuestionStatus.DECIDED  # untouched
    assert "duetclaude/wordtally" in out[0].reason and "other/repo" in out[0].reason


def test_client_repo_contradicting_the_ruling_is_denied(tmp_path: Path) -> None:
    """The current client's repo is part of the identity: a client
    scoped to other/repo cannot carry a duetclaude/wordtally ruling."""
    q = _merge_question()
    runs, questions, rec = _setup(tmp_path, q)
    gh = _MergeGH("aaa1111", repo="other/repo")

    out = _apply(runs, questions, gh)

    assert out[0].status == "reasked" and gh.merged == []
    after = runs.get(rec.decision_id)
    assert after is not None and after.escalated_question_id == str(q.id)


def test_fully_consistent_identity_still_routes(tmp_path: Path) -> None:
    """No regression to #716's passing fixtures: question, run,
    manifest and client all naming duetclaude/wordtally#5 routes."""
    q = _merge_question()
    runs, questions, rec = _setup(tmp_path, q)
    gh = _MergeGH("aaa1111", repo="duetclaude/wordtally")

    out = _apply(runs, questions, gh)

    assert [o.status for o in out] == ["applied"] and out[0].action == "merge"
    after = runs.get(rec.decision_id)
    assert after is not None and after.review_status == "not_started"
    assert gh.merged == []


# ---- (c) the immutable application receipt ---------------------------------------


def test_real_apply_path_receipt_feeds_the_lead_record(tmp_path: Path) -> None:
    """The real merge route clears escalated_at_head; the lead record
    must still read the ruling as applied, at the escalated head, from
    the receipt — no hand-stamped head."""
    q = _merge_question()
    runs, questions, rec = _setup(tmp_path, q)
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh)
    assert [o.status for o in out] == ["applied"]

    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.escalated_at_head is None  # cleared by the real route
    assert after.ruling_receipt_question_id == str(q.id)
    assert after.ruling_receipt_action == "merge"
    assert after.ruling_receipt_head == "aaa1111"
    assert after.ruling_receipt_result == "routed"

    decision = lead_decision_for_ruling(question=q, run=after)
    assert decision.object["outcome"] == "applied"
    assert decision.object["head"] == "aaa1111"
    assert decision.object["applied_action"] == "merge"


def test_real_close_path_receipt_feeds_the_lead_record(tmp_path: Path) -> None:
    """Same receipt discipline on a carried-out (non-merge) action.

    Repair B round 3: a close is left to the owner (GitHub's close has no
    head condition), so the carried-out action here is another round; the
    close's own receipt reads "waiting"."""
    q = _question(
        QuestionStatus.DECIDED,
        decision="Another round.",
        pr_action="another_round",
        related_pr_number=5,
        related_pr_repo="duetclaude/wordtally",
        related_pr_url=URL,
    )
    runs, questions, rec = _setup(tmp_path, q)
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh)
    assert [o.status for o in out] == ["applied"]

    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.ruling_receipt_result == "applied"
    assert after.ruling_receipt_head == "aaa1111"
    decision = lead_decision_for_ruling(question=q, run=after)
    assert decision.object["outcome"] == "applied"
    assert decision.object["head"] == "aaa1111"


def test_a_close_ruling_is_left_to_the_owner_with_a_waiting_receipt(tmp_path: Path) -> None:
    q = _question(
        QuestionStatus.DECIDED,
        decision="Close the PR.",
        pr_action="close",
        related_pr_number=5,
        related_pr_repo="duetclaude/wordtally",
        related_pr_url=URL,
    )
    runs, questions, rec = _setup(tmp_path, q)
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh)
    assert out[0].status == "waiting" and gh.closed == [] and gh.comments == []
    after = runs.get(rec.decision_id)
    assert after is not None and after.ruling_receipt_result == "waiting"


def test_denied_receipt_never_promotes_after_a_later_escalation(tmp_path: Path) -> None:
    """A consent-denied ruling stamps a denied receipt; a subsequent
    escalation re-setting escalated_at_head must not promote the
    denied ruling to applied on the lead record."""
    q = _merge_question()
    runs, questions, rec = _setup(tmp_path, q)
    gh = _MergeGH("aaa1111")

    out = _apply(runs, questions, gh, settings_for=lambda _r, _q: _merge_settings(consent=False))
    assert out[0].status == "waiting"

    after = runs.get(rec.decision_id)
    assert after is not None
    assert after.ruling_receipt_result == "denied"
    assert after.ruling_receipt_head == "aaa1111"

    # A subsequent escalation on the same run re-sets the mutable head.
    after.escalated_question_id = str(uuid4())
    after.escalated_at_head = "bbb2222"
    runs.update(after)
    reloaded = runs.get(rec.decision_id)
    assert reloaded is not None

    decision = lead_decision_for_ruling(question=q, run=reloaded)
    assert decision.object["outcome"] == "denied"  # never "applied"
    assert decision.object["head"] == "aaa1111"  # the receipt's head, not the new one
    assert "applied_action" not in decision.object
