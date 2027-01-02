import pytest

from minions.approval.store import DecisionStore
from minions.models.decision import Decision, DecisionStatus, DecisionType


def _decision(project: str = "Demo", risk: str = "low") -> Decision:
    return Decision(
        project=project,
        type=DecisionType.FEATURE,
        summary="Test sprint",
        rationale="for unit test",
        risk=risk,
        proposer_role="manager",
        proposer_agent_id=f"manager@{project}",
    )


def test_save_and_get(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    store.save(d)
    fetched = store.get(d.id)
    assert fetched is not None
    assert fetched.id == d.id
    assert fetched.project == "Demo"


def test_get_missing_returns_none(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    assert store.get("00000000-0000-0000-0000-000000000000") is None


def test_list_by_status(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    a = _decision("Demo")
    b = _decision("demo_three")
    store.save(a)
    store.save(b)
    pending = store.list_by_status(DecisionStatus.PENDING)
    assert {d.id for d in pending} == {a.id, b.id}
    assert store.list_by_status(DecisionStatus.APPROVED) == []


def test_update_status_records_resolution(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    store.save(d)
    updated = store.update_status(d.id, DecisionStatus.APPROVED, reason="LGTM")
    assert updated.status == DecisionStatus.APPROVED
    assert updated.resolved_at is not None
    assert updated.resolved_reason == "LGTM"
    # Persisted across re-load:
    assert store.get(d.id).status == DecisionStatus.APPROVED


def test_update_status_missing_raises(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    with pytest.raises(KeyError):
        store.update_status("00000000-0000-0000-0000-000000000000", DecisionStatus.APPROVED)


MARK = {"effect": "merged", "pr_number": 7, "reason": "merged"}


def _marked(store: DecisionStore, status: DecisionStatus = DecisionStatus.APPROVED) -> Decision:
    d = _decision()
    d.__pydantic_extra__ = {"recovery_mark": dict(MARK)}
    store.save(d)
    if status is not DecisionStatus.PENDING:
        store.update_status(
            d.id, status, reason="approved" if status is DecisionStatus.APPROVED else None
        )
        # update_status rewrote the record from its own read; the mark survives.
    return d


def test_settle_marked_settles_at_the_origin_and_clears_the_mark(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _marked(store)
    done = store.settle_marked(
        d.id,
        mark_key="recovery_mark",
        expect_mark=MARK,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    assert done.resolved_reason == "merged" and done.resolved_at is not None
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.EXECUTED
    assert (got.model_extra or {}).get("recovery_mark") is None


def test_settle_marked_preserves_a_terminal_owner_answer(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _marked(store, DecisionStatus.PENDING)
    store.update_status(d.id, DecisionStatus.REJECTED, reason="owner declined")
    done = store.settle_marked(
        d.id,
        mark_key="recovery_mark",
        expect_mark=MARK,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="the dossier PR was merged by hand",
    )
    assert done is not None and done.status is DecisionStatus.REJECTED
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.REJECTED
    assert got.resolved_reason == "owner declined"
    assert (got.model_extra or {}).get("recovery_mark") is None


def test_settle_marked_refuses_a_marker_it_does_not_own(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _marked(store)
    # A different marker value: another writer's recovery, not this caller's.
    assert (
        store.settle_marked(
            d.id,
            mark_key="recovery_mark",
            expect_mark={"effect": "merged", "pr_number": 8},
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    # No marker at all under the key.
    assert (
        store.settle_marked(
            d.id,
            mark_key="other_mark",
            expect_mark=MARK,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    # A tenant mismatch (both sides named) also refuses.
    other = _decision()
    other.tenant_id = "tenant-a"
    other.__pydantic_extra__ = {"recovery_mark": dict(MARK)}
    store.save(other)
    store.update_status(other.id, DecisionStatus.APPROVED)
    assert (
        store.settle_marked(
            other.id,
            mark_key="recovery_mark",
            expect_mark=MARK,
            expect_tenant="tenant-b",
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    got_other = store.get(other.id)
    assert got_other is not None and got_other.status is DecisionStatus.APPROVED
    assert (got_other.model_extra or {}).get("recovery_mark") == MARK
    # Nothing was written by any of the refusals.
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.APPROVED
    assert (got.model_extra or {}).get("recovery_mark") == MARK
    # And a missing record is a quiet None, not a raise.
    assert (
        store.settle_marked(
            "00000000-0000-0000-0000-000000000000",
            mark_key="recovery_mark",
            expect_mark=MARK,
        )
        is None
    )


def test_settle_marked_binds_the_tenant_exactly_missing_vs_present(tmp_path):
    """#534 r9: the marked CAS binds the tenant exactly — an unstamped
    record is not interchangeable with a stamped one, in either
    direction (r8 refused only when both sides named a tenant)."""
    store = DecisionStore(tmp_path / "decisions.json")
    unstamped = _marked(store)  # tenant_id None
    assert (
        store.settle_marked(
            unstamped.id,
            mark_key="recovery_mark",
            expect_mark=MARK,
            expect_tenant="tenant-a",
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    stamped = _decision()
    stamped.tenant_id = "tenant-a"
    stamped.__pydantic_extra__ = {"recovery_mark": dict(MARK)}
    store.save(stamped)
    store.update_status(stamped.id, DecisionStatus.APPROVED)
    assert (
        store.settle_marked(
            stamped.id,
            mark_key="recovery_mark",
            expect_mark=MARK,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
        )
        is None
    )
    # Neither refusal wrote anything.
    for d, status in ((unstamped, DecisionStatus.APPROVED), (stamped, DecisionStatus.APPROVED)):
        got = store.get(d.id)
        assert got is not None and got.status is status
        assert (got.model_extra or {}).get("recovery_mark") == MARK


def test_settle_marked_also_clear_drops_companion_keys(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    d.__pydantic_extra__ = {"recovery_mark": dict(MARK), "attempt": {"effect": "merge_attempt"}}
    store.save(d)
    store.update_status(d.id, DecisionStatus.APPROVED)
    done = store.settle_marked(
        d.id,
        mark_key="recovery_mark",
        expect_mark=MARK,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        also_clear=("attempt",),
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    got = store.get(d.id)
    assert got is not None
    assert (got.model_extra or {}).get("recovery_mark") is None
    assert (got.model_extra or {}).get("attempt") is None


def test_patch_extra_merges_onto_the_fresh_record(tmp_path):
    """#534 r9: the guarded patch touches only the extras of the
    record as stored — a concurrent writer's fields survive a patch
    issued from a stale copy, and the patch never writes a status."""
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    store.save(d)
    store.update_status(d.id, DecisionStatus.APPROVED, reason="approved")
    # A concurrent writer lands metadata and the owner's later answer.
    fresh = store.get(d.id)
    assert fresh is not None
    fresh.__pydantic_extra__ = {"later_receipt": {"via": "independent writer"}}
    store.save(fresh)
    store.update_status(d.id, DecisionStatus.REJECTED, reason="owner declined")
    patched = store.patch_extra(
        d.id, {"dossier_merge_attempt": {"pr_number": 7}}, expect_tenant=None
    )
    assert patched is not None and patched.status is DecisionStatus.REJECTED
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.REJECTED
    assert got.resolved_reason == "owner declined"
    assert (got.model_extra or {}).get("later_receipt") == {"via": "independent writer"}
    assert (got.model_extra or {}).get("dossier_merge_attempt") == {"pr_number": 7}
    # Tenant binding is exact, and a missing record is a quiet None.
    assert store.patch_extra(d.id, {"x": 1}, expect_tenant="tenant-a") is None
    assert (
        store.patch_extra("00000000-0000-0000-0000-000000000000", {"x": 1}, expect_tenant=None)
        is None
    )
    got = store.get(d.id)
    assert got is not None and (got.model_extra or {}).get("x") is None


def test_settle_guarded_settles_only_at_the_origin(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    store.save(d)
    done = store.settle_guarded(
        d.id,
        expect_tenant=None,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="the dossier PR was merged by hand",
    )
    assert done is not None and done.status is DecisionStatus.TIMED_OUT
    assert done.resolved_reason == "the dossier PR was merged by hand"
    # A second settle from the same origin no longer applies.
    again = store.settle_guarded(
        d.id,
        expect_tenant=None,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="rewritten",
    )
    assert again is not None and again.resolved_reason == "the dossier PR was merged by hand"


def test_settle_guarded_preserves_a_terminal_owner_answer(tmp_path):
    """#534 r9, Dot HOLD point 1 at the store level: the guarded
    settle reads the record fresh under the lock, so an owner answer
    that landed after the caller's copy was read is preserved exactly
    — and clear_keys still land in the same write."""
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    d.__pydantic_extra__ = {"dossier_merge_attempt": {"pr_number": 7}}
    store.save(d)
    store.update_status(d.id, DecisionStatus.APPROVED)
    store.update_status(d.id, DecisionStatus.REJECTED, reason="owner declined")
    done = store.settle_guarded(
        d.id,
        expect_tenant=None,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged by hand",
        clear_keys=("dossier_merge_attempt",),
    )
    assert done is not None and done.status is DecisionStatus.REJECTED
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.REJECTED
    assert got.resolved_reason == "owner declined"
    assert (got.model_extra or {}).get("dossier_merge_attempt") is None
    # Tenant binding is exact, missing-vs-present included.
    assert (
        store.settle_guarded(
            d.id,
            expect_tenant="tenant-a",
            origin_status=DecisionStatus.REJECTED,
            target_status=DecisionStatus.EXECUTED,
        )
        is None
    )


def test_patch_extra_expectations_make_a_conditional_claim(tmp_path):
    """#534 r10: patch_extra can carry the caller's expectations of
    the record it patches — the merge attempt's pre-send claim. The
    write lands only while every expectation holds against the
    record as read in the same locked step (status, project, bound
    extras, absent keys); any mismatch is a quiet None with nothing
    written, so a claim that loses its race — above all to a
    terminal owner answer — refuses before any external effect."""
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    d.__pydantic_extra__ = {"bound_key": "draft-1"}
    store.save(d)
    store.update_status(d.id, DecisionStatus.APPROVED, reason="approved")
    claim = {"dossier_merge_attempt": {"pr_number": 7, "state": "intent"}}
    got = store.patch_extra(
        d.id,
        claim,
        expect_tenant=None,
        expect_status=DecisionStatus.APPROVED,
        expect_project="Demo",
        expect_extra={"bound_key": "draft-1"},
        expect_absent=("dossier_merge_attempt",),
    )
    assert got is not None and got.status is DecisionStatus.APPROVED
    assert (got.model_extra or {}).get("dossier_merge_attempt") == claim["dossier_merge_attempt"]
    # A second claim while the attempt stands refuses, and writes nothing.
    assert (
        store.patch_extra(
            d.id,
            {"dossier_merge_attempt": {"pr_number": 8}},
            expect_tenant=None,
            expect_status=DecisionStatus.APPROVED,
            expect_absent=("dossier_merge_attempt",),
        )
        is None
    )
    got = store.get(d.id)
    assert got is not None
    assert (got.model_extra or {}).get("dossier_merge_attempt") == claim["dossier_merge_attempt"]
    # A terminal owner answer refuses the claim and is preserved exactly.
    store.update_status(d.id, DecisionStatus.REJECTED, reason="owner withdrew")
    assert (
        store.patch_extra(
            d.id,
            {"other": 1},
            expect_tenant=None,
            expect_status=DecisionStatus.APPROVED,
        )
        is None
    )
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.REJECTED
    assert got.resolved_reason == "owner withdrew"
    assert (got.model_extra or {}).get("other") is None
    # A wrong project or a mismatched bound extra refuses too.
    d2 = _decision()
    d2.__pydantic_extra__ = {"bound_key": "draft-1"}
    store.save(d2)
    assert store.patch_extra(d2.id, {"x": 1}, expect_tenant=None, expect_project="Other") is None
    assert (
        store.patch_extra(
            d2.id, {"x": 1}, expect_tenant=None, expect_extra={"bound_key": "draft-2"}
        )
        is None
    )
    assert (
        store.patch_extra(
            d2.id, {"x": 1}, expect_tenant=None, expect_extra={"bound_key": "draft-1"}
        )
        is not None
    )


def test_patch_extra_binds_the_pr_url_exactly(tmp_path):
    """#534 r11: patch_extra can bind the record's PR URL as a field —
    part of the exact pin the merge claim sends on. An expected URL
    matches only that URL, and an expected None matches only a
    record that carries none: absent-vs-present refuses in both
    directions, in the same locked step as the write."""
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    d.pr_url = "https://github.test/pr/7"
    store.save(d)
    assert store.patch_extra(d.id, {"x": 1}, expect_tenant=None, expect_pr_url=None) is None
    assert (
        store.patch_extra(
            d.id, {"x": 1}, expect_tenant=None, expect_pr_url="https://github.test/pr/8"
        )
        is None
    )
    assert (
        store.patch_extra(
            d.id, {"x": 1}, expect_tenant=None, expect_pr_url="https://github.test/pr/7"
        )
        is not None
    )
    legacy = _decision()
    store.save(legacy)
    assert (
        store.patch_extra(legacy.id, {"x": 1}, expect_tenant=None, expect_pr_url=None) is not None
    )
    assert (
        store.patch_extra(
            legacy.id,
            {"x": 1},
            expect_tenant=None,
            expect_pr_url="https://github.test/pr/7",
        )
        is None
    )
    # No expectation placed: the URL is not checked at all.
    assert store.patch_extra(d.id, {"y": 2}, expect_tenant=None) is not None


def test_the_guarded_settles_refuse_a_replaced_companion_attempt(tmp_path):
    """#534 r11: settle_guarded and settle_marked can carry the
    caller's exact expectation of the companion merge attempt their
    clear would erase. When another writer has replaced the attempt,
    the guarded write refuses outright — nothing settled, nothing
    cleared — so a stale pass never erases the replacement claim;
    the caller retries without the clear to settle its own effect."""
    store = DecisionStore(tmp_path / "decisions.json")
    mine = {"attempt_id": "mine", "state": "confirmed"}
    replacement = {"attempt_id": "replacement", "state": "intent"}
    d = _decision()
    d.__pydantic_extra__ = {"dossier_merge_attempt": dict(replacement)}
    store.save(d)
    store.update_status(d.id, DecisionStatus.APPROVED)
    assert (
        store.settle_guarded(
            d.id,
            expect_tenant=None,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            clear_keys=("dossier_merge_attempt",),
            expect_extra={"dossier_merge_attempt": mine},
        )
        is None
    )
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.APPROVED
    assert (got.model_extra or {}).get("dossier_merge_attempt") == replacement
    # The exact current attempt clears and settles in the same write.
    done = store.settle_guarded(
        d.id,
        expect_tenant=None,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        clear_keys=("dossier_merge_attempt",),
        expect_extra={"dossier_merge_attempt": replacement},
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    got = store.get(d.id)
    assert got is not None
    assert (got.model_extra or {}).get("dossier_merge_attempt") is None
    # settle_marked: the same guard on the marked finish.
    d2 = _decision()
    marker = {"effect": "merged", "pr_number": 7}
    d2.__pydantic_extra__ = {
        "dossier_merge_reconcile": dict(marker),
        "dossier_merge_attempt": dict(replacement),
    }
    store.save(d2)
    store.update_status(d2.id, DecisionStatus.APPROVED)
    assert (
        store.settle_marked(
            d2.id,
            mark_key="dossier_merge_reconcile",
            expect_mark=marker,
            also_clear=("dossier_merge_attempt",),
            expect_extra={"dossier_merge_attempt": mine},
        )
        is None
    )
    got = store.get(d2.id)
    assert got is not None
    assert (got.model_extra or {}).get("dossier_merge_reconcile") == marker
    assert (got.model_extra or {}).get("dossier_merge_attempt") == replacement
    done = store.settle_marked(
        d2.id,
        mark_key="dossier_merge_reconcile",
        expect_mark=marker,
        also_clear=("dossier_merge_attempt",),
        expect_extra={"dossier_merge_attempt": replacement},
    )
    assert done is not None
    got = store.get(d2.id)
    assert got is not None
    assert (got.model_extra or {}).get("dossier_merge_reconcile") is None
    assert (got.model_extra or {}).get("dossier_merge_attempt") is None


def test_the_guarded_settles_bind_the_pr_url_exactly(tmp_path):
    """#534 r12: settle_guarded and settle_marked can bind the
    record's PR URL as a field — the last piece of the exact pin
    the merge finish settles on, mirroring patch_extra's r11
    binding. An expected URL matches only that URL, and an expected
    None matches only a record that carries none: a mismatch
    refuses the whole write (nothing settled, nothing cleared), in
    the same locked step."""
    store = DecisionStore(tmp_path / "decisions.json")
    d = _decision()
    d.pr_url = "https://github.test/pr/7"
    store.save(d)
    store.update_status(d.id, DecisionStatus.APPROVED)
    assert (
        store.settle_guarded(
            d.id,
            expect_tenant=None,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            expect_pr_url="https://github.test/pr/8",
        )
        is None
    )
    assert (
        store.settle_guarded(
            d.id,
            expect_tenant=None,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            expect_pr_url=None,
        )
        is None
    )
    got = store.get(d.id)
    assert got is not None and got.status is DecisionStatus.APPROVED
    done = store.settle_guarded(
        d.id,
        expect_tenant=None,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        expect_pr_url="https://github.test/pr/7",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    # No expectation placed: the URL is not checked at all.
    d2 = _decision()
    d2.pr_url = "https://github.test/pr/9"
    store.save(d2)
    store.update_status(d2.id, DecisionStatus.APPROVED)
    done = store.settle_guarded(
        d2.id,
        expect_tenant=None,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    # settle_marked: the same binding on the marked finish.
    marker = {"effect": "merged", "pr_number": 7}
    d3 = _decision()
    d3.pr_url = "https://github.test/pr/7"
    d3.__pydantic_extra__ = {"dossier_merge_reconcile": dict(marker)}
    store.save(d3)
    store.update_status(d3.id, DecisionStatus.APPROVED)
    assert (
        store.settle_marked(
            d3.id,
            mark_key="dossier_merge_reconcile",
            expect_mark=marker,
            expect_pr_url=None,
        )
        is None
    )
    got = store.get(d3.id)
    assert got is not None
    assert (got.model_extra or {}).get("dossier_merge_reconcile") == marker
    done = store.settle_marked(
        d3.id,
        mark_key="dossier_merge_reconcile",
        expect_mark=marker,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        expect_pr_url="https://github.test/pr/7",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    got = store.get(d3.id)
    assert got is not None
    assert (got.model_extra or {}).get("dossier_merge_reconcile") is None
