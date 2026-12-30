"""The admission claim and attempt receipts (throughput-value T-2, #751).

Covers Dot's identity-and-claim fixtures (tasks.md, "From Dot on #765"):
two visits for one order pay once, a lapsed claim is reconciled without a
second paid attempt, another revision or approval holds nothing, the fourth
attempt never starts, machinery never needs the owner, and a terminal
receipt is written once. Pure rules and the JSON store; the native Postgres
run is tests/test_order_claims_postgres.py.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.models.question import QuestionRecord, QuestionStatus
from minions.orders.approval_store import (
    ApprovalRecord,
    ApprovalStore,
    Revocation,
    TenantScopeError,
)
from minions.orders.claim_store import ClaimStore, ClaimStoreLike
from minions.orders.claims import (
    MAX_ATTEMPTS,
    Attempt,
    ClaimError,
    Episode,
    ReceiptConflictError,
    blocks_order_attempt,
    canonical_pr,
    decide,
    outcome_receipt,
    views,
)
from minions.orders.identity import OrderIdentity
from tests.test_order_approvals import NOW, OTHER, T, plan, scope

PR = "https://github.com/acme/tally/pull/7"
HEAD = "a" * 40
LEASE = timedelta(minutes=30)
D = scope().decision_id


def approve(
    st: ApprovalStore, *, at: timedelta = timedelta(hours=-1), **over: object
) -> ApprovalRecord:
    rec, _ = st.record(scope(**over), plan(), war_room_id=None, approval_event_id=str(uuid4()),
                       approved_at=NOW + at, approved_by="owner")  # fmt: skip
    return rec


@pytest.fixture
def approvals(tmp_path: Path) -> ApprovalStore:
    return ApprovalStore(tmp_path / "approvals.json")


@pytest.fixture
def approval(approvals: ApprovalStore) -> ApprovalRecord:
    return approve(approvals)


#: The owner's questions the store may read (tenant, id) -> record.
QUESTIONS: dict[tuple[str, str], QuestionRecord] = {}


@pytest.fixture
def store(tmp_path: Path, approvals: ApprovalStore) -> ClaimStoreLike:
    QUESTIONS.clear()
    return ClaimStore(
        tmp_path / "claims.json",
        approvals=approvals,
        questions=lambda t, q: QUESTIONS.get((t, q)),
    )


def owner_answered(att: Attempt, *, asked: timedelta, answered: timedelta, **over: object) -> str:
    """File the owner's answer to the question bound to ``att``; its id."""
    q = QuestionRecord(
        project="tally", asker_role="engineer", asker_agent_id="engineer@tally",
        target_role="operator", question="Which way?", related_decision_id=att.identity.decision_id,
        blocks=blocks_order_attempt(att.attempt_id), status=QuestionStatus.ANSWERED,
        answer="Yes, retry.", answered_by="operator", answered_at=NOW + answered,
        created_at=NOW + asked,
    )  # fmt: skip
    q = q.model_copy(update=over)
    QUESTIONS[(att.tenant_id, str(q.id))] = q
    return str(q.id)


def order(a: ApprovalRecord, i: int = 0) -> OrderIdentity:
    return a.orders[i]


def claim(
    st: ClaimStoreLike,
    a: ApprovalRecord | None,
    ident: OrderIdentity,
    *,
    at: timedelta = timedelta(0),
    purpose: str = "initial_open",
    episode: Episode | None = None,
):  # type: ignore[no-untyped-def]
    # The store reads the current approval itself; ``a`` is never passed (#809 r2).
    return st.claim(ident, purpose=purpose, now=NOW + at, lease=LEASE, episode=episode)  # type: ignore[arg-type]


def opened(st: ClaimStoreLike, att: Attempt, at: timedelta = timedelta(minutes=5)) -> None:
    assert (
        st.finish(att, "pr_opened", reason="opened", now=NOW + at, evidence={"pr_url": PR})
        == "written"
    )


# ---------- one active claim ----------


def test_two_visits_for_one_order_pay_once(store: ClaimStoreLike, approval: ApprovalRecord) -> None:
    ident = order(approval)
    paid: list[str] = []

    def visit(_: int) -> str:
        r = claim(store, approval, ident)
        if r.attempt is not None and store.holds(r.attempt, NOW):
            paid.append(r.attempt.attempt_id)  # the fake provider call
        return r.decision.result

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(visit, range(8)))
    assert results.count("claim") == 1 and results.count("duplicate") == 7
    assert len(paid) == 1
    # A restart of the same visit sees the claim, too.
    assert claim(store, approval, ident).decision.reason == "claimed"


def test_initial_open_is_terminal_but_a_repair_may_follow(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    opened(store, att)
    again = claim(store, approval, ident, at=timedelta(hours=1))
    assert (again.decision.result, again.decision.reason) == ("duplicate", "pr_opened")
    ep = Episode(pr_url=PR + "/", head_sha=HEAD, ruling_id="review-1")
    rep = claim(store, approval, ident, at=timedelta(hours=1), purpose="repair", episode=ep)
    assert rep.decision.result == "claim" and rep.attempt is not None
    # One active claim per order, whatever the purpose.
    assert claim(store, approval, ident, at=timedelta(hours=1)).decision.reason == "claimed"
    assert store.finish(rep.attempt, "repaired", reason="pushed", now=NOW + timedelta(hours=1, minutes=5),
                        evidence={"head_sha": "b" * 40, "pr_url": PR}) == "written"  # fmt: skip
    # The same episode twice calls the provider once.
    dup = claim(store, approval, ident, at=timedelta(hours=2), purpose="repair", episode=ep)
    assert (dup.decision.result, dup.decision.reason) == ("duplicate", "repaired")
    # A new review at a new head is a new episode.
    ep2 = Episode(pr_url=PR, head_sha="b" * 40, ruling_id="review-2")
    assert claim(
        store, approval, ident, at=timedelta(hours=2), purpose="repair", episode=ep2
    ).attempt


def test_a_repair_needs_the_orders_own_pr(store: ClaimStoreLike, approval: ApprovalRecord) -> None:
    ident = order(approval)
    ep = Episode(pr_url=PR, head_sha=HEAD, ruling_id="r")
    assert claim(store, approval, ident, purpose="repair", episode=ep).decision.reason == "no_pr"
    att = claim(store, approval, ident).attempt
    assert att is not None
    opened(store, att)
    other = Episode(pr_url="https://github.com/acme/tally/pull/8", head_sha=HEAD, ruling_id="r")
    later = timedelta(hours=1)
    assert (
        claim(store, approval, ident, at=later, purpose="repair", episode=other).decision.reason
        == "not_the_orders_pr"
    )
    rep = claim(store, approval, ident, at=later, purpose="repair", episode=ep).attempt
    assert rep is not None
    with pytest.raises(ClaimError, match="repair cannot end pr_opened"):
        store.finish(rep, "pr_opened", reason="x", now=NOW + later, evidence={"pr_url": PR})


# ---------- lapsed claims and uncertain results ----------


def test_a_lapsed_claim_is_reconciled_never_paid_again(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    late = LEASE + timedelta(minutes=1)
    assert not store.holds(att, NOW + late)
    r = claim(store, approval, ident, at=late)
    assert (r.decision.result, r.decision.reason) == ("reconcile", "lease_expired")
    assert r.recorded_uncertain == (att.attempt_id,) and r.attempt is None
    # Still uncertain: a second visit is told to reconcile again, no claim.
    assert claim(store, approval, ident, at=late).decision.reason == "uncertain"
    # The ambiguous PR write is reconciled to the existing PR: no new attempt.
    assert store.reconcile(att, "pr_opened", reason="found the PR", now=NOW + late,
                           evidence={"pr_url": PR}) == "reconciled"  # fmt: skip
    assert claim(store, approval, ident, at=late).decision.reason == "pr_opened"
    assert len(store.history(ident)) == 1


def test_a_late_real_result_lands_as_the_reconciliation(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    late = LEASE + timedelta(minutes=1)
    claim(store, approval, ident, at=late)  # records uncertain
    assert (
        store.finish(att, "pr_opened", reason="opened", now=NOW + late, evidence={"pr_url": PR})
        == "reconciled"
    )
    assert (
        store.finish(att, "pr_opened", reason="opened", now=NOW + late, evidence={"pr_url": PR})
        == "duplicate"
    )
    with pytest.raises(ReceiptConflictError):
        store.finish(att, "retryable", reason="empty", now=NOW + late)
    (view,) = store.history(ident)
    assert view.state(NOW + late) == "pr_opened"


def test_a_terminal_receipt_is_written_once(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    att = claim(store, approval, order(approval)).attempt
    assert att is not None
    opened(store, att)
    opened_again = store.finish(att, "pr_opened", reason="opened", now=NOW + timedelta(minutes=9),
                                evidence={"pr_url": PR})  # fmt: skip
    assert opened_again == "duplicate"
    with pytest.raises(ReceiptConflictError):
        store.finish(att, "held_owner", reason="question", now=NOW + timedelta(minutes=9))
    with pytest.raises(ClaimError, match="only an uncertain"):
        store.reconcile(att, "retryable", reason="x", now=NOW + timedelta(minutes=9))


# ---------- retries, holds, machinery ----------


def test_the_fourth_attempt_never_starts(store: ClaimStoreLike, approval: ApprovalRecord) -> None:
    ident = order(approval)
    t = timedelta(0)
    for n, wait in enumerate((timedelta(hours=1), timedelta(hours=4), None), start=1):
        r = claim(store, approval, ident, at=t)
        assert (
            r.decision.result == "claim" and r.attempt is not None and r.attempt.attempt_number == n
        )
        assert (
            store.finish(r.attempt, "retryable", reason="no allowed file changes", now=NOW + t)
            == "written"
        )
        if wait is None:
            break
        early = claim(store, approval, ident, at=t + wait - timedelta(minutes=1))
        assert early.decision.result == "backoff" and early.decision.not_before == NOW + t + wait
        t += wait
    held = claim(store, approval, ident, at=t + timedelta(days=1))
    assert (held.decision.result, held.decision.reason) == ("held", "retry_budget")


def test_machinery_never_needs_the_owner_or_spends_the_budget(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    for i in range(5):
        r = claim(store, approval, ident, at=timedelta(minutes=i))
        assert r.decision.result == "claim" and r.attempt is not None
        assert r.attempt.attempt_number == i + 1  # counted, but never a retry
        store.finish(
            r.attempt, "machinery", reason="provider outage", now=NOW + timedelta(minutes=i)
        )
    assert claim(store, approval, ident, at=timedelta(minutes=9)).decision.result == "claim"


def test_a_hold_waits_for_the_owners_answer(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    store.finish(att, "held_owner", reason="needs a ruling", now=NOW + timedelta(minutes=1))
    assert claim(store, approval, ident, at=timedelta(days=3)).decision.reason == "held_owner"
    qid = owner_answered(att, asked=timedelta(minutes=2), answered=timedelta(days=2))
    # #809 r4: an answer's words never reopen it; the hold stands.
    with pytest.raises(ClaimError, match="typed retry release"):
        store.reopen(att, question_id=qid, reason="owner answered", now=NOW + timedelta(days=3))
    r = claim(store, approval, ident, at=timedelta(days=3))
    assert r.decision.reason == "held_owner" and r.attempt is None
    assert len(store.history(ident)) == 1


def test_owner_only_work_holds_with_zero_retries(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    store.finish(att, "owner_action_required", reason="delete two stale branches", now=NOW)
    for day in range(1, 4):
        assert (
            claim(store, approval, ident, at=timedelta(days=day)).decision.reason
            == "owner_action_required"
        )
    assert len(store.history(ident)) == 1


def test_a_reopened_hold_gets_a_fresh_budget(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    t = timedelta(0)
    last = None
    for _ in range(3):
        r = claim(store, approval, ident, at=t)
        assert r.attempt is not None
        store.finish(r.attempt, "retryable", reason="empty", now=NOW + t)
        last = r.attempt
        t += timedelta(hours=5)
    assert claim(store, approval, ident, at=t).decision.reason == "retry_budget"
    assert last is not None
    # Only the owner's answer reopens it, on the last attempt; a retry, or an
    # earlier attempt, does not.
    first = store.history(ident)[0].attempt
    with pytest.raises(ClaimError, match="only a hold"):
        store.reopen(
            first,
            question_id=owner_answered(first, asked=t, answered=t),
            reason="answered",
            now=NOW + t,
        )
    qid = owner_answered(last, asked=t - timedelta(hours=4), answered=t)
    with pytest.raises(ClaimError, match="typed retry release"):
        store.reopen(last, question_id=qid, reason="owner corrected the plan", now=NOW + t)
    assert claim(store, approval, ident, at=t).decision.reason == "retry_budget"
    # The budget rule itself: once a reopened receipt exists (the typed
    # release's future writer), the order gets a fresh budget.
    hist = store.history(ident)
    rec = outcome_receipt(
        last, "reopened", reason="typed release", now=NOW + t,
        evidence={"question_id": qid}, kind="reopened",
    )  # fmt: skip
    receipts = [r for v in hist for r in (v.outcome, v.reconciled, v.reopened) if r is not None]
    fresh = views([v.attempt for v in hist], [*receipts, rec])
    assert decide(fresh, purpose=last.purpose, episode=None, now=NOW + t).result == "claim"


# ---------- authorization and scope ----------


def test_another_revision_approval_or_generation_holds_nothing(
    approvals: ApprovalStore, store: ClaimStoreLike
) -> None:
    a = approve(approvals)
    ident = order(a)
    att = claim(store, a, ident).attempt
    assert att is not None and store.holds(att, NOW)
    # A re-approval (new epoch) of the same plan: the old claim no longer holds.
    b = approve(approvals, at=timedelta(minutes=-30))
    assert b.epoch != a.epoch and not store.holds(att, NOW)
    # Revoked (no current approval): nothing holds, nothing is claimed.
    approvals.revoke(D, Revocation(tenant_id=T, epoch=b.epoch, revoked_at=NOW, revoked_by="owner",
                                   reason="stop"))  # fmt: skip
    assert not store.holds(att, NOW)
    assert claim(store, None, ident, at=timedelta(hours=1)).decision.result == "refused"
    # Another generation, or an order the approval did not freeze, is refused.
    c = approve(approvals, at=timedelta(minutes=1))
    other_gen = order(c).model_copy(update={"generation": 2})
    assert claim(store, c, other_gen, at=timedelta(hours=1)).decision.result == "refused"
    other_rev = order(c).model_copy(update={"order_revision": "f" * 64})
    assert claim(store, c, other_rev, at=timedelta(hours=1)).decision.result == "refused"


def test_a_tenant_scope_reaches_only_its_own_orders(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    with tenant_scope(T):
        assert claim(store, approval, ident).attempt is not None
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        store.history(ident)


def test_bad_inputs_are_refused(store: ClaimStoreLike, approval: ApprovalRecord) -> None:
    ident = order(approval)
    assert claim(store, approval, ident, purpose="repair").decision.result == "refused"
    with pytest.raises(ValueError):
        Episode(pr_url="https://example.com/pull/1", head_sha=HEAD, ruling_id="r")
    with pytest.raises(ValueError):
        Episode(pr_url=PR, head_sha="abc", ruling_id="r")
    att = claim(store, approval, ident).attempt
    assert att is not None
    with pytest.raises(ValueError):
        store.finish(att, "pr_opened", reason="opened", now=NOW)  # no PR named
    with pytest.raises(ValueError):
        store.finish(att, "merged", reason="no", now=NOW)
    with pytest.raises(ValueError):
        store.finish(att, "retryable", reason="x", now=NOW, evidence={"secret": "y"})
    with pytest.raises(ClaimError, match="predate"):
        store.finish(att, "retryable", reason="x", now=NOW - timedelta(minutes=1))
    assert canonical_pr("https://github.com/Acme/Tally.git/pull/007/") == PR


def test_a_tampered_history_is_refused_on_read(
    tmp_path: Path, approvals: ApprovalStore, approval: ApprovalRecord
) -> None:
    import json

    st = ClaimStore(tmp_path / "c.json", approvals=approvals)
    ident = order(approval)
    att = claim(st, approval, ident).attempt
    assert att is not None
    data = json.loads((tmp_path / "c.json").read_text())
    data["attempts"][0]["claim_epoch"] = 2  # a gap: epochs are contiguous from 1
    (tmp_path / "c.json").write_text(json.dumps(data))
    with pytest.raises(ClaimError, match="contiguous"):
        st.history(ident)


# ---------- #809 r2: Dot's counterexamples ----------


def test_the_store_reads_authority_itself_never_the_callers(
    approvals: ApprovalStore, store: ClaimStoreLike
) -> None:
    a = approve(approvals)
    ident = order(a)
    att = claim(store, a, ident).attempt
    assert att is not None
    approvals.revoke(D, Revocation(tenant_id=T, epoch=a.epoch, revoked_at=NOW, revoked_by="owner",
                                   reason="stop"))  # fmt: skip
    # The stale record is no argument any more: the store reads none current.
    assert not store.holds(att, NOW + timedelta(minutes=1))
    other = order(a, 1) if len(a.orders) > 1 else ident
    assert claim(store, a, other, at=timedelta(minutes=1)).decision.result == "refused"
    # A later approval of the same plan authorizes new claims, not the old one.
    b = approve(approvals, at=timedelta(minutes=2))
    assert not store.holds(att, NOW + timedelta(minutes=3))
    if other != ident:
        assert claim(store, b, other, at=timedelta(minutes=3)).attempt is not None


def test_a_missing_approval_store_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        ClaimStore(tmp_path / "c.json")  # type: ignore[call-arg]


def test_a_claim_cannot_predate_its_approval(
    approvals: ApprovalStore, store: ClaimStoreLike
) -> None:
    a = approve(approvals, at=timedelta(hours=1))
    r = claim(store, a, order(a), at=timedelta(minutes=30))
    assert (r.decision.result, r.decision.reason) == (
        "refused",
        "a claim cannot predate its approval",
    )
    att = claim(store, a, order(a), at=timedelta(hours=2)).attempt
    assert att is not None
    # The fence before the claim's own time holds nothing.
    assert not store.holds(att, NOW + timedelta(hours=1, minutes=59))
    assert store.holds(att, NOW + timedelta(hours=2, minutes=1))


def test_a_foreign_pr_is_never_the_orders(store: ClaimStoreLike, approval: ApprovalRecord) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    with pytest.raises(ClaimError, match="own repository"):
        store.finish(att, "pr_opened", reason="opened", now=NOW + timedelta(minutes=1),
                     evidence={"pr_url": "https://github.com/other/foreign/pull/7"})  # fmt: skip
    opened(store, att)
    ep = Episode(pr_url=PR, head_sha=HEAD, ruling_id="r")
    rep = claim(store, approval, ident, at=timedelta(hours=1), purpose="repair", episode=ep).attempt
    assert rep is not None
    for evidence in (
        {"head_sha": "b" * 40},  # names no PR
        {"head_sha": "b" * 40, "pr_url": "https://github.com/acme/tally/pull/8"},  # another PR
        {"head_sha": "b" * 40, "pr_url": "https://github.com/other/foreign/pull/7"},
    ):
        with pytest.raises(ClaimError, match="episode's own PR"):
            store.finish(rep, "repaired", reason="pushed", now=NOW + timedelta(hours=1, minutes=1),
                         evidence=evidence)  # fmt: skip


def test_time_only_moves_forward_per_order(store: ClaimStoreLike, approval: ApprovalRecord) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    # Lapsed at +31m and recorded uncertain then.
    late = LEASE + timedelta(minutes=1)
    assert claim(store, approval, ident, at=late).decision.reason == "lease_expired"
    # A reconciliation dated +1m (before the lapse it resolves) is refused.
    with pytest.raises(ClaimError, match="predate"):
        store.reconcile(att, "retryable", reason="nothing", now=NOW + timedelta(minutes=1))
    assert store.reconcile(att, "retryable", reason="nothing", now=NOW + late) == "reconciled"
    # The backoff runs from the reconciliation: +61m is still inside it.
    r = claim(store, approval, ident, at=timedelta(minutes=61))
    assert r.decision.result == "backoff" and r.decision.not_before == NOW + late + timedelta(
        hours=1
    )
    # A claim dated before the history is refused.
    assert claim(store, approval, ident, at=timedelta(minutes=5)).decision.result == "refused"


def test_only_the_bound_current_owner_answer_reopens(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    store.finish(att, "held_owner", reason="needs a ruling", now=NOW + timedelta(minutes=7))
    now = NOW + timedelta(hours=1)
    cases = {
        "no such question": "q-1",
        "after the hold": owner_answered(att, asked=timedelta(minutes=1), answered=timedelta(minutes=30)),
        "follow the hold": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=3)),
        "not answered": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                       status=QuestionStatus.ASKED),
        "owner's answer": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                         answered_by="product_owner"),
        "one on this attempt": owner_answered(att, asked=timedelta(minutes=8),
                                              answered=timedelta(minutes=9), blocks="decision:x"),
        "another decision": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                           related_decision_id=str(uuid4())),
        "follow the hold ": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(hours=2)),
        # #809 r3 (Dot): both after the hold, but answered before it was asked.
        "follow the question": owner_answered(att, asked=timedelta(minutes=20), answered=timedelta(minutes=10)),
        "follow the ask": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                         asked_at=NOW + timedelta(minutes=12)),
        # #809 r3 (Dot): an answer is not a release.
        "keep it held": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                       answer="No, keep it held."),
        "conditional": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                      answer="Yes, retry if CI is green"),
        "free text": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                    answer="This way."),
        "stale": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                approval_stale_reason="the plan changed since"),
        "typed": owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
                                owner_answer_episode={"version": 1}),
    }  # fmt: skip
    for why, qid in cases.items():
        with pytest.raises(ClaimError):
            store.reopen(att, question_id=qid, reason="answered", now=now)
        assert why
    # #809 r4 (Dot): even a well-bound, well-timed "Yes, retry." is refused.
    good = owner_answered(att, asked=timedelta(minutes=8), answered=timedelta(minutes=9))
    with pytest.raises(ClaimError, match="typed retry release"):
        store.reopen(att, question_id=good, reason="answered", now=now)
    assert claim(store, approval, ident, at=timedelta(hours=1)).decision.reason == "held_owner"
    # A reopening dated before the hold is refused by the receipt rules
    # themselves, for the typed release's future writer too.
    hist = store.history(ident)
    early = outcome_receipt(
        att, "reopened", reason="typed release", now=NOW + timedelta(minutes=7, seconds=-30),
        evidence={"question_id": good}, kind="reopened",
    )  # fmt: skip
    receipts = [r for v in hist for r in (v.outcome, v.reconciled, v.reopened) if r is not None]
    with pytest.raises(ClaimError, match="predate its hold"):
        views([v.attempt for v in hist], [*receipts, early])


def test_an_unreadable_history_is_refused_never_empty(
    tmp_path: Path, approvals: ApprovalStore, approval: ApprovalRecord
) -> None:
    st = ClaimStore(tmp_path / "c.json", approvals=approvals)
    ident = order(approval)
    assert claim(st, approval, ident).attempt is not None
    for bad in ("", "{", "[]", '{"attempts": {}}', '{"receipts": []}'):
        (tmp_path / "c.json").write_text(bad)
        with pytest.raises(ClaimError, match="refusing to treat it as empty"):
            claim(st, approval, ident, at=timedelta(hours=1))
        with pytest.raises(ClaimError):
            st.history(ident)


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("Should this order remain held?", "Yes"),  # Dot r3's probe: a yes to holding
        ("Retry this order?", "Yes, retry."),
        ("Which way?", "Retry."),
        ("Which way?", "OK - try again"),
        ("Which way?", "go ahead please"),
        ("Which way?", "No, keep it held."),
        ("Which way?", "Yes, retry if CI is green"),
    ],
)
def test_809_r4_no_answer_text_reopens_and_no_attempt_follows(
    store: ClaimStoreLike, approval: ApprovalRecord, question: str, answer: str
) -> None:
    ident = order(approval)
    att = claim(store, approval, ident).attempt
    assert att is not None
    store.finish(att, "held_owner", reason="needs a ruling", now=NOW + timedelta(minutes=7))
    qid = owner_answered(
        att, asked=timedelta(minutes=8), answered=timedelta(minutes=9),
        question=question, answer=answer,
    )  # fmt: skip
    with pytest.raises(ClaimError, match="typed retry release"):
        store.reopen(att, question_id=qid, reason="answered", now=NOW + timedelta(hours=1))
    r = claim(store, approval, ident, at=timedelta(hours=2))
    assert r.decision.reason == "held_owner" and r.attempt is None
    assert [v.reopened for v in store.history(ident)] == [None]


def test_809_r3_the_retry_budget_is_a_ceiling(
    store: ClaimStoreLike, approval: ApprovalRecord
) -> None:
    ident = order(approval)
    t = timedelta(0)
    for _ in range(MAX_ATTEMPTS):
        att = claim(store, approval, ident, at=t).attempt
        assert att is not None
        store.finish(att, "retryable", reason="flaky", now=NOW + t)
        t += timedelta(hours=5)
    assert claim(store, approval, ident, at=t).decision.reason == "retry_budget"
    # A caller can be stricter, never looser.
    with pytest.raises(ClaimError, match="at most 3"):
        store.claim(
            ident, purpose="initial_open", now=NOW + t, lease=LEASE, episode=None,
            max_attempts=MAX_ATTEMPTS + 1,
        )  # fmt: skip
