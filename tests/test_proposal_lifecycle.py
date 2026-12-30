"""#389: a pending proposal is re-checked, withdrawn when it no longer holds,
and nudged once when it ages. No model call anywhere in this path."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from minions.approval.store import DecisionStore
from minions.crews.plan_grounding import PLANNER_VERSION
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.scheduled.proposal_lifecycle import (
    NUDGE_AFTER,
    PRE_KNOWLEDGE,
    SUPERSEDED_MARKER,
    WITHDRAWN_PREFIX,
    ProposalContext,
    run_proposal_lifecycle,
)
from tests.test_plan_grounding import _profile

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

BAD = PlanItem(
    title="Confirm CI pipeline is live and green on main",
    acceptance_criteria="A passing GitHub Actions run is visible on main.",
)
GOOD = PlanItem(title="Add a changelog", acceptance_criteria="CHANGELOG.md exists.")


def _proposal(item: PlanItem, *, age: timedelta = timedelta(hours=1), sprint: int = 3) -> Decision:
    d = Decision(
        project="demo-site",
        type=DecisionType.FEATURE,
        summary=f"Sprint {sprint} proposal for demo-site",
        rationale="r",
        diff_or_plan="plan",
        proposer_role="manager",
        proposer_agent_id="manager@demo-site",
        proposer_display_name="m",
        sprint_number=sprint,
        structured_plan=StructuredSprintPlan(goal="g", features=[item]),
        tenant_id="t1",
    )
    d.created_at = NOW - age
    return d


class _Sent:
    def __init__(self) -> None:
        self.mail: list[tuple[str, str]] = []
        self.events: list[tuple[str, dict[str, object]]] = []

    def notify(self, subject: str, body: str) -> None:
        self.mail.append((subject, body))

    def record(self, event: str, d: Decision, extra: dict[str, object]) -> None:
        self.events.append((event, extra))


def _run(
    tmp_path: Path, d: Decision, *, ctx: ProposalContext | None, sent: _Sent
) -> tuple[Any, DecisionStore]:
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)
    result = run_proposal_lifecycle(
        [d],
        context_for=lambda _d: ctx,
        store=store,
        notify=sent.notify,
        record=sent.record,
        now=NOW,
    )
    return result, store


def test_a_proposal_that_no_longer_holds_is_withdrawn_with_its_reason(tmp_path: Path) -> None:
    sent = _Sent()
    d = _proposal(BAD)
    result, store = _run(tmp_path, d, ctx=ProposalContext(profile=_profile()), sent=sent)
    assert [x.id for x in result.withdrawn] == [d.id]
    after = store.get(d.id)
    assert after is not None
    assert after.status is DecisionStatus.TIMED_OUT
    assert (after.resolved_reason or "").startswith(WITHDRAWN_PREFIX)
    assert "assumes CI exists" in (after.resolved_reason or "")
    assert "unstamped" in (after.resolved_reason or "")  # no planner stamp on it
    assert [e for e, _ in sent.events] == ["proposal_withdrawn"]


def test_the_owner_hears_about_a_withdrawal_exactly_once(tmp_path: Path) -> None:
    sent = _Sent()
    d = _proposal(BAD)
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)
    kwargs: dict[str, Any] = {
        "context_for": lambda _d: ProposalContext(profile=_profile()),
        "store": store,
        "notify": sent.notify,
        "record": sent.record,
        "now": NOW,
    }
    run_proposal_lifecycle([d], **kwargs)
    # The next pass lists only what is still pending: the withdrawn one is not.
    run_proposal_lifecycle(store.list_by_status(DecisionStatus.PENDING), **kwargs)
    assert len(sent.mail) == 1
    assert "withdrawn" in sent.mail[0][0]


def test_a_valid_proposal_is_left_byte_identical(tmp_path: Path) -> None:
    sent = _Sent()
    d = _proposal(GOOD)
    before = d.model_dump_json()
    result, store = _run(tmp_path, d, ctx=ProposalContext(profile=_profile()), sent=sent)
    assert result.withdrawn == [] and result.nudged == []
    assert result.checked == 1
    after = store.get(d.id)
    assert after is not None and after.status is DecisionStatus.PENDING
    assert after.model_dump_json() == before
    assert sent.mail == [] and sent.events == []


def test_an_unreadable_repo_never_withdraws(tmp_path: Path) -> None:
    sent = _Sent()
    d = _proposal(BAD)
    for ctx in (None, ProposalContext(profile=None)):
        result, store = _run(tmp_path, d, ctx=ctx, sent=sent)
        assert result.withdrawn == []
        after = store.get(d.id)
        assert after is not None and after.status is DecisionStatus.PENDING


def test_an_aged_proposal_is_nudged_once(tmp_path: Path) -> None:
    sent = _Sent()
    d = _proposal(GOOD, age=NUDGE_AFTER + timedelta(hours=1))
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)
    kwargs: dict[str, Any] = {
        "context_for": lambda _d: ProposalContext(profile=_profile()),
        "store": store,
        "notify": sent.notify,
        "record": sent.record,
        "now": NOW,
    }
    first = run_proposal_lifecycle([d], **kwargs)
    second = run_proposal_lifecycle(store.list_by_status(DecisionStatus.PENDING), **kwargs)
    assert len(first.nudged) == 1 and second.nudged == []
    assert len(sent.mail) == 1 and "has waited 49h" in sent.mail[0][0]
    assert [e for e, _ in sent.events] == ["proposal_aged"]
    kept = store.get(d.id)
    assert kept is not None and kept.status is DecisionStatus.PENDING


def test_a_young_proposal_is_not_nudged(tmp_path: Path) -> None:
    sent = _Sent()
    result, _ = _run(
        tmp_path,
        _proposal(GOOD, age=NUDGE_AFTER - timedelta(hours=1)),
        ctx=ProposalContext(profile=_profile()),
        sent=sent,
    )
    assert result.nudged == [] and sent.mail == []


def test_a_notification_failure_does_not_undo_the_withdrawal(tmp_path: Path) -> None:
    d = _proposal(BAD)
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)

    def broken(_s: str, _b: str) -> None:
        raise RuntimeError("smtp down")

    run_proposal_lifecycle(
        [d],
        context_for=lambda _d: ProposalContext(profile=_profile()),
        store=store,
        notify=broken,
        record=_Sent().record,
        now=NOW,
    )
    after = store.get(d.id)
    assert after is not None and after.status is DecisionStatus.TIMED_OUT


def test_a_stamped_current_proposal_does_not_blame_the_build(tmp_path: Path) -> None:
    d = _proposal(BAD)
    d.__pydantic_extra__ = {"planner_version": PLANNER_VERSION}
    _, store = _run(tmp_path, d, ctx=ProposalContext(profile=_profile()), sent=_Sent())
    after = store.get(d.id)
    assert after is not None and "minted by planner build" not in (after.resolved_reason or "")


def test_dry_runs_and_plan_less_decisions_are_ignored(tmp_path: Path) -> None:
    sent = _Sent()
    dry = _proposal(BAD)
    dry.summary = "[DRY RUN] Sprint 3 proposal"
    bare = _proposal(BAD)
    bare.structured_plan = None
    store = DecisionStore(tmp_path / "decisions.json")
    result = run_proposal_lifecycle(
        [dry, bare],
        context_for=lambda _d: ProposalContext(profile=_profile()),
        store=store,
        notify=sent.notify,
        record=sent.record,
        now=NOW,
    )
    assert result.checked == 0 and sent.mail == []


def test_a_waiting_proposal_is_reminded_again_every_72h(tmp_path: Path) -> None:
    """Beta design rule 4: ideate's proposal got one nudge at 48h (Dec 22),
    then nothing while it kept waiting."""
    from minions.scheduled.proposal_lifecycle import NUDGE_REPEAT

    sent = _Sent()
    d = _proposal(GOOD, age=NUDGE_AFTER + timedelta(hours=1))
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)

    def run(now: datetime) -> Any:
        return run_proposal_lifecycle(
            store.list_by_status(DecisionStatus.PENDING),
            context_for=lambda _d: ProposalContext(profile=_profile()),
            store=store,
            notify=sent.notify,
            record=sent.record,
            now=now,
        )

    assert len(run(NOW).nudged) == 1
    assert run(NOW + NUDGE_REPEAT - timedelta(hours=1)).nudged == []
    assert len(run(NOW + NUDGE_REPEAT).nudged) == 1
    assert len(sent.mail) == 2


def test_an_undelivered_reminder_is_tried_again(tmp_path: Path) -> None:
    d = _proposal(GOOD, age=NUDGE_AFTER + timedelta(hours=1))
    store = DecisionStore(tmp_path / "decisions.json")
    store.save(d)
    events: list[str] = []

    def broken(_s: str, _b: str) -> None:
        raise RuntimeError("smtp down")

    result = run_proposal_lifecycle(
        [d],
        context_for=lambda _d: ProposalContext(profile=_profile()),
        store=store,
        notify=broken,
        record=lambda e, *_a: events.append(e),
        now=NOW,
    )
    assert result.nudged == []
    kept = store.get(d.id)
    assert kept is not None and not (kept.__pydantic_extra__ or {}).get("age_nudged_at")


# ---- #808: a pre-knowledge proposal parks planning forever --------------------


def test_808_a_pre_knowledge_proposal_is_withdrawn_as_superseded(tmp_path: Path) -> None:
    sent = _Sent()
    d = _proposal(GOOD)  # holds against the repo; only the stamp is missing
    assert d.structured_plan is not None and d.structured_plan.knowledge == {}
    ctx = ProposalContext(profile=_profile(), knowledge_on=True)
    result, store = _run(tmp_path, d, ctx=ctx, sent=sent)
    assert [x.id for x in result.withdrawn] == [d.id]
    after = store.get(d.id)
    assert after is not None and after.status is DecisionStatus.TIMED_OUT
    reason = after.resolved_reason or ""
    assert reason.startswith(f"{WITHDRAWN_PREFIX}: superseded: ")
    assert "before company knowledge was on" in reason
    assert "no longer holds against the repo" not in reason
    assert "planned before company knowledge was on" in sent.mail[0][1]
    assert sent.events[0][1]["reasons"] == [PRE_KNOWLEDGE]


def test_808_even_when_the_repo_is_unreadable(tmp_path: Path) -> None:
    # Superseded is about the record, not the repo: no profile still withdraws.
    sent = _Sent()
    result, _ = _run(
        tmp_path, _proposal(GOOD), ctx=ProposalContext(profile=None, knowledge_on=True), sent=sent
    )
    assert len(result.withdrawn) == 1


def test_808_off_or_unknown_knowledge_never_withdraws(tmp_path: Path) -> None:
    for ctx in (ProposalContext(profile=_profile()), None):
        sent = _Sent()
        result, store = _run(tmp_path, _proposal(GOOD), ctx=ctx, sent=sent)
        assert result.withdrawn == [] and sent.events == []


def test_808_fires_once_the_re_mint_carries_a_stamp(tmp_path: Path) -> None:
    # Every plan minted since K-3 carries a stamp, even with knowledge off
    # for it at the time, so its re-mint is never withdrawn for this.
    for stamp in ({"enabled": True, "tenant_id": "t1"}, {"enabled": False}, {"missing": "x"}):
        d = _proposal(GOOD)
        assert d.structured_plan is not None
        d.structured_plan.knowledge = stamp
        sent = _Sent()
        result, _ = _run(
            tmp_path, d, ctx=ProposalContext(profile=_profile(), knowledge_on=True), sent=sent
        )
        assert result.withdrawn == [], stamp


def test_808_also_lists_what_no_longer_holds(tmp_path: Path) -> None:
    sent = _Sent()
    _, store = _run(
        tmp_path,
        _proposal(BAD),
        ctx=ProposalContext(profile=_profile(), knowledge_on=True),
        sent=sent,
    )
    after = store.get(_proposal_id(store))
    reason = after.resolved_reason or "" if after else ""
    assert reason.startswith(f"{WITHDRAWN_PREFIX}: superseded: ")
    assert "It also no longer holds against the repo" in reason
    assert "assumes CI exists" in reason


def _proposal_id(store: DecisionStore) -> Any:
    return store.list_all()[0].id


# ---- #808 r1 (Dot): a withdrawal never overwrites the owner's decision -------


class _OwnerActsDuringRead:
    """A context reader that approves (or rejects) the proposal in the store
    while the sweep is reading the repo, as an owner clicking in HQ would."""

    def __init__(self, store: DecisionStore, status: DecisionStatus, ctx: ProposalContext):
        self.store, self.status, self.ctx = store, status, ctx

    def __call__(self, d: Decision) -> ProposalContext:
        self.store.update_status(d.id, self.status, reason="owner")
        return self.ctx


def test_808_r1_an_owner_decision_during_the_read_stands(tmp_path: Path) -> None:
    for status in (DecisionStatus.APPROVED, DecisionStatus.REJECTED):
        store = DecisionStore(tmp_path / f"{status.value}.json")
        d = _proposal(BAD)
        store.save(d)
        sent = _Sent()
        ctx = ProposalContext(profile=_profile(), knowledge_on=True)
        result = run_proposal_lifecycle(
            [d],
            context_for=_OwnerActsDuringRead(store, status, ctx),
            store=store,
            notify=sent.notify,
            record=sent.record,
            now=NOW,
        )
        after = store.get(d.id)
        assert after is not None and after.status is status
        assert after.resolved_reason == "owner"
        assert result.withdrawn == [] and [x.id for x in result.skipped] == [d.id]
        assert sent.mail == [] and sent.events == []


def test_808_r1_the_record_carries_a_versioned_marker_and_a_second_sweep_is_quiet(
    tmp_path: Path,
) -> None:
    store = DecisionStore(tmp_path / "decisions.json")
    d = _proposal(GOOD)
    store.save(d)
    sent = _Sent()
    kwargs: dict[str, Any] = {
        "context_for": lambda _d: ProposalContext(profile=_profile(), knowledge_on=True),
        "store": store,
        "notify": sent.notify,
        "record": sent.record,
        "now": NOW,
    }
    run_proposal_lifecycle([d], **kwargs)
    # A stale caller still holding the pending copy changes nothing.
    again = run_proposal_lifecycle([d], **kwargs)
    after = store.get(d.id)
    assert after is not None
    assert (after.__pydantic_extra__ or {}).get("superseded_marker") == SUPERSEDED_MARKER
    assert sent.events[0][1]["superseded_marker"] == SUPERSEDED_MARKER
    assert again.withdrawn == [] and len(sent.mail) == 1
    # The owner is told what is true: nothing claims a new plan exists.
    assert "can propose a new sprint" in sent.mail[0][1]
    assert "will plan a fresh sprint" not in sent.mail[0][1]


def test_808_r1_json_store_racing_expiries_close_it_once(tmp_path: Path) -> None:
    import threading

    store = DecisionStore(tmp_path / "decisions.json")
    d = _proposal(GOOD)
    store.save(d)
    results: list[object] = []
    barrier = threading.Barrier(6)

    def go(n: int) -> None:
        barrier.wait()
        results.append(store.expire_pending(d.id, f"withdrawn {n}"))

    threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r is not None for r in results) == 1
    after = store.get(d.id)
    assert after is not None and after.status is DecisionStatus.TIMED_OUT


# ---- #808 r2 (Dot): a reminder never writes back a stale copy ---------------


def _nudge_world(tmp_path: Path) -> tuple[DecisionStore, Decision, _Sent]:
    store = DecisionStore(tmp_path / "decisions.json")
    d = _proposal(GOOD, age=NUDGE_AFTER + timedelta(hours=1))
    store.save(d)
    return store, d, _Sent()


def test_808_r2_a_withdrawal_during_the_reminder_send_stands(tmp_path: Path) -> None:
    store, d, sent = _nudge_world(tmp_path)

    def notify(subject: str, body: str) -> None:
        # Another visit withdraws it as superseded while the mail goes out.
        assert store.expire_pending(d.id, "superseded", {"superseded_marker": SUPERSEDED_MARKER})
        sent.notify(subject, body)

    result = run_proposal_lifecycle(
        [d],
        context_for=lambda _d: ProposalContext(profile=_profile()),
        store=store,
        notify=notify,
        record=sent.record,
        now=NOW,
    )
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.TIMED_OUT
    assert (got.__pydantic_extra__ or {})["superseded_marker"] == SUPERSEDED_MARKER
    assert "age_nudged_at" not in (got.__pydantic_extra__ or {})
    assert result.nudged == [] and len(result.stale_nudges) == 1
    assert sent.events == [("proposal_aged", {"age_hours": 49, "delivered": True, "stale": True})]
    # The next sweep sees nothing pending: no second withdrawal mail.
    again = run_proposal_lifecycle(
        store.list_by_status(DecisionStatus.PENDING),
        context_for=lambda _d: ProposalContext(profile=_profile(), knowledge_on=True),
        store=store,
        notify=sent.notify,
        record=sent.record,
        now=NOW,
    )
    assert again.checked == 0 and len(sent.mail) == 1


def test_808_r2_an_owner_approval_during_the_reminder_send_stands(tmp_path: Path) -> None:
    for status in (DecisionStatus.APPROVED, DecisionStatus.REJECTED):
        store, d, sent = _nudge_world(tmp_path / status.value)

        def notify(subject: str, body: str, d: Decision = d, store: DecisionStore = store,
                   status: DecisionStatus = status, sent: _Sent = sent) -> None:  # fmt: skip
            store.update_status(d.id, status, reason="owner")
            sent.notify(subject, body)

        run_proposal_lifecycle(
            [d],
            context_for=lambda _d: ProposalContext(profile=_profile()),
            store=store,
            notify=notify,
            record=sent.record,
            now=NOW,
        )
        got = store.get(d.id)
        assert got is not None and got.status is status and got.resolved_reason == "owner"


def test_808_r2_a_reminder_is_not_sent_for_a_proposal_resolved_since_the_list(
    tmp_path: Path,
) -> None:
    store, d, sent = _nudge_world(tmp_path)
    store.update_status(d.id, DecisionStatus.APPROVED, reason="owner")
    result = run_proposal_lifecycle(
        [d],  # the list was read while it was still pending
        context_for=lambda _d: ProposalContext(profile=_profile()),
        store=store,
        notify=sent.notify,
        record=sent.record,
        now=NOW,
    )
    assert sent.mail == [] and result.skipped == [d]
    assert store.get(d.id).status is DecisionStatus.APPROVED  # type: ignore[union-attr]


def test_808_r2_the_stamp_writes_only_its_own_fields(tmp_path: Path) -> None:
    store, d, sent = _nudge_world(tmp_path)
    stale = d.model_copy(update={"summary": "stale copy"})
    run_proposal_lifecycle(
        [stale],
        context_for=lambda _d: ProposalContext(profile=_profile()),
        store=store,
        notify=sent.notify,
        record=sent.record,
        now=NOW,
    )
    got = store.get(d.id)
    assert got is not None and got.summary == d.summary
    assert (got.__pydantic_extra__ or {})["age_nudges_sent"] == 1
