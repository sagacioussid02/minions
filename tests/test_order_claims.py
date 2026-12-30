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
from minions.orders.approval_store import (
    ApprovalRecord,
    ApprovalStore,
    Revocation,
    TenantScopeError,
)
from minions.orders.claim_store import ClaimStore, ClaimStoreLike
from minions.orders.claims import (
    Attempt,
    ClaimError,
    Episode,
    ReceiptConflictError,
    canonical_pr,
)
from minions.orders.identity import OrderIdentity
from tests.test_order_approvals import NOW, OTHER, T, plan, scope

PR = "https://github.com/acme/tally/pull/7"
HEAD = "a" * 40
LEASE = timedelta(minutes=30)
D = scope().decision_id


def approve(tmp_path: Path, **over: object) -> ApprovalRecord:
    st = ApprovalStore(tmp_path / f"approvals-{uuid4().hex}.json")
    rec, _ = st.record(scope(**over), plan(), war_room_id=None, approval_event_id=str(uuid4()),
                       approved_at=NOW - timedelta(hours=1), approved_by="owner")  # fmt: skip
    return rec


@pytest.fixture
def approval(tmp_path: Path) -> ApprovalRecord:
    return approve(tmp_path)


@pytest.fixture
def store(tmp_path: Path) -> ClaimStoreLike:
    return ClaimStore(tmp_path / "claims.json")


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
    return st.claim(ident, purpose=purpose, approval=a, now=NOW + at, lease=LEASE, episode=episode)  # type: ignore[arg-type]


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
        if r.attempt is not None and store.holds(r.attempt, approval, NOW):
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
                        evidence={"head_sha": "b" * 40}) == "written"  # fmt: skip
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
    assert not store.holds(att, approval, NOW + late)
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
    store.finish(att, "held_owner", reason="needs a ruling", now=NOW + timedelta(minutes=1),
                 evidence={"question_id": "q-1"})  # fmt: skip
    assert claim(store, approval, ident, at=timedelta(days=3)).decision.reason == "held_owner"
    assert (
        store.reopen(att, question_id="q-1", reason="owner answered", now=NOW + timedelta(days=3))
        == "written"
    )
    assert (
        store.reopen(att, question_id="q-1", reason="owner answered", now=NOW + timedelta(days=3))
        == "duplicate"
    )
    r = claim(store, approval, ident, at=timedelta(days=3))
    assert r.decision.result == "claim" and r.attempt is not None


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
        store.reopen(first, question_id="q-9", reason="answered", now=NOW + t)
    assert (
        store.reopen(last, question_id="q-9", reason="owner corrected the plan", now=NOW + t)
        == "written"
    )
    r = claim(store, approval, ident, at=t)
    assert r.decision.result == "claim" and r.attempt is not None and r.attempt.attempt_number == 1


# ---------- authorization and scope ----------


def test_another_revision_approval_or_generation_holds_nothing(
    tmp_path: Path, store: ClaimStoreLike
) -> None:
    a = approve(tmp_path)
    ident = order(a)
    att = claim(store, a, ident).attempt
    assert att is not None
    # A re-approval (new epoch) of the same plan: the old claim no longer holds.
    b = approve(tmp_path)
    assert b.epoch != a.epoch and not store.holds(att, b, NOW)
    # No current approval (revoked): nothing holds, nothing is claimed.
    assert not store.holds(att, None, NOW)
    assert claim(store, None, ident).decision.result == "refused"
    # Another generation's approval does not authorize this order.
    g2 = approve(tmp_path, generation=2)
    assert claim(store, g2, ident).decision.result == "refused"
    # An order the approval did not freeze (another revision) is refused.
    other_rev = ident.model_copy(update={"order_revision": "f" * 64})
    assert claim(store, a, other_rev).decision.result == "refused"
    assert Revocation  # imported for the revoked case above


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


def test_a_tampered_history_is_refused_on_read(tmp_path: Path, approval: ApprovalRecord) -> None:
    import json

    st = ClaimStore(tmp_path / "c.json")
    ident = order(approval)
    att = claim(st, approval, ident).attempt
    assert att is not None
    data = json.loads((tmp_path / "c.json").read_text())
    data["attempts"][0]["claim_epoch"] = 2  # a gap: epochs are contiguous from 1
    (tmp_path / "c.json").write_text(json.dumps(data))
    with pytest.raises(ClaimError, match="contiguous"):
        st.history(ident)
