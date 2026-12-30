"""Lesson bindings, events and closes (company-knowledge K-5 step 2, #750)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.db.connection import tenant_scope
from minions.lessons.provenance import (
    TrustedBinding,
    UntrustedSourceError,
    bind_from_retro,
    closes_from,
    decays_trusted,
    retro_source_id,
    verify_binding,
)
from minions.lessons.state import LessonEvent, LessonScope, UnboundLessonError, status
from minions.lessons.store import (
    BindingConflictError,
    LessonStore,
    LessonTenantScopeError,
    NotAdmissibleError,
)
from minions.models.learning import AgentLearningRecord
from minions.retro.model import LessonCandidate, Retro, retro_id
from minions.retro.store import RetroStore
from minions.sprint_audit.close_pass import TerminalReceipt, terminal_receipt_id

T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
OTHER_T = "9d24dd7e-0000-4000-8000-000000000001"
P = "59e955fb-353b-4169-809f-591698462ed3"
P2 = "08bb9b05-bc60-40bc-9147-2aefc1d59301"
T0 = datetime(2026, 12, 1, tzinfo=UTC)
D = "decision-1"
REV = "a" * 64

CANDIDATE = LessonCandidate(
    seat="engineer", cause="preflight:test", text="Preflight failed at step test.",
    count=2, receipt_ids=["r-2", "r-1"],
)  # fmt: skip


def retro(
    *, tenant: str = T, project_id: str = P, generation: int = 1, decision: str = D,
    window: datetime = T0, status: str = "written", lessons: list[LessonCandidate] | None = None,
    project: str = "go-tally",
) -> Retro:  # fmt: skip
    rid = retro_id(tenant, project_id, generation, decision, window)
    return Retro(
        id=rid, tenant_id=tenant, project_id=project_id, project=project, generation=generation,
        decision_id=decision, window_start=window,
        terminal_receipt_id=terminal_receipt_id(tenant, project, decision),
        status=status,  # type: ignore[arg-type]
        lessons=[CANDIDATE] if lessons is None else lessons,
        created_at=window + timedelta(days=7),
        written_at=window + timedelta(days=7) if status == "written" else None,
    )  # fmt: skip


def lesson(r: Retro, **kw: object) -> AgentLearningRecord:
    base: dict[str, object] = {
        "agent_id": "engineer@go-tally", "role": "engineer", "project": "go-tally",
        "kind": "process", "fact": CANDIDATE.text, "source_type": "retro",
        "source_id": retro_source_id(r.id, "engineer", "preflight:test"), "confidence": "medium",
        "created_at": T0 + timedelta(days=7),
    }  # fmt: skip
    base.update(kw)
    return AgentLearningRecord.model_validate(base)


BOUND = T0 + timedelta(days=8)


def ev(scope: LessonScope, state: str, minutes: int, **kw: object) -> LessonEvent:
    t = BOUND + timedelta(minutes=minutes)
    base: dict[str, object] = {
        "scope": scope, "state": state, "decision_id": "d-plan", "run_id": "run-a",
        "source_time": t, "observed_at": t,
    }  # fmt: skip
    if state != "presented":
        base["order_id"] = "order-1"
        base["order_revision"] = REV
    if state in ("applied", "verified"):
        base["evidence"] = "check:go-test" if state == "applied" else "check_receipt:ci-1"
    base.update(kw)
    return LessonEvent.model_validate(base)


# ---- provenance (pure) ------------------------------------------------------


def test_binding_comes_from_the_written_retro_not_the_caller() -> None:
    r = retro()
    rec = lesson(r)
    tb = bind_from_retro(rec, r, bound_at=BOUND)
    assert (tb.binding.tenant_id, tb.binding.project_id, tb.binding.generation) == (T, P, 1)
    assert tb.binding.seat == "engineer" and tb.protection == "standard"
    assert tb.source_ref == r.id and tb.terminal_receipt_id == r.terminal_receipt_id
    assert verify_binding(rec, tb, r) == tb.scope
    # The same candidate with other receipts is another source revision.
    moved = r.model_copy(update={"lessons": [CANDIDATE.model_copy(update={"receipt_ids": ["x"]})]})
    with pytest.raises(UnboundLessonError):
        verify_binding(rec, tb, moved)
    with pytest.raises(UnboundLessonError):
        verify_binding(rec, tb, None)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"source_type": "engineer_run"}, "only a lesson recorded from a retro"),
        ({"source_id": "not-a-retro"}, "not a retro lesson source id"),
        ({"fact": "Something else."}, "does not say"),
        ({"role": "reviewer"}, "seat"),
        ({"project": "ts-tally"}, "project name"),
        ({"themes": ["Safety"]}, "labels claim"),
        ({"source_type": "retro", "agent_id": "x", "themes": ["security"]}, "labels claim"),
    ],
)
def test_untrusted_sources_are_refused(change: dict[str, object], why: str) -> None:
    r = retro()
    with pytest.raises(UntrustedSourceError, match=why):
        bind_from_retro(lesson(r, **change), r, bound_at=BOUND)


def test_only_a_written_retro_of_that_id_with_one_candidate_binds() -> None:
    r = retro()
    rec = lesson(r)
    with pytest.raises(UntrustedSourceError, match="written"):
        bind_from_retro(rec, retro(status="pending"), bound_at=BOUND)
    other = retro(decision="decision-2")
    with pytest.raises(UntrustedSourceError, match="another retro"):
        bind_from_retro(rec, other, bound_at=BOUND)
    with pytest.raises(UntrustedSourceError, match="single candidate"):
        bind_from_retro(rec, retro(lessons=[]), bound_at=BOUND)
    with pytest.raises(UntrustedSourceError, match="single candidate"):
        bind_from_retro(rec, retro(lessons=[CANDIDATE, CANDIDATE]), bound_at=BOUND)
    with pytest.raises(UntrustedSourceError, match="before its retro"):
        bind_from_retro(rec, r, bound_at=T0)
    forged = r.model_copy(update={"tenant_id": OTHER_T})  # id no longer its scope
    with pytest.raises(UntrustedSourceError, match="another retro"):
        bind_from_retro(rec, forged, bound_at=BOUND)
    # A non-canonical spelling of the source id is refused.
    upper = lesson(r, source_id=f"{r.id.upper()}#engineer:preflight:test")
    with pytest.raises(UntrustedSourceError, match="canonical"):
        bind_from_retro(upper, r, bound_at=BOUND)


def test_protection_follows_the_source_not_a_label() -> None:
    r = retro()
    tb = bind_from_retro(lesson(r), r, bound_at=BOUND)
    raw = tb.model_dump(mode="json")
    raw["protection"] = "owner"
    with pytest.raises(ValidationError, match="standard"):
        TrustedBinding.model_validate(raw)
    raw = tb.model_dump(mode="json")
    raw["source_item"] = "reviewer:preflight:test"
    with pytest.raises(ValidationError, match="another seat"):
        TrustedBinding.model_validate(raw)


def receipt(r: Retro, *, cutoff: datetime, kind: str = "floor", **kw: object) -> TerminalReceipt:
    base: dict[str, object] = {
        "id": r.terminal_receipt_id, "kind": kind, "tenant_id": r.tenant_id,
        "project": r.project, "decision_id": r.decision_id, "cutoff": cutoff,
    }  # fmt: skip
    base.update(kw)
    return TerminalReceipt.model_validate(base)


def test_closes_are_scoped_terminal_receipts_and_decay_uses_them() -> None:
    r0 = retro()
    rec = lesson(r0)
    tb = bind_from_retro(rec, r0, bound_at=BOUND)
    scope = tb.scope
    retros = [retro(decision=f"d{i}", window=T0 + timedelta(days=7 * i)) for i in range(1, 5)]
    terminals = {
        (x.tenant_id, x.project, x.decision_id): receipt(
            x, cutoff=x.window_start + timedelta(days=7)
        )
        for x in retros
    }
    # Noise that must never count: another project, generation, tenant; a
    # receipt that is not the retro's; a legacy backfill.
    noise = [
        retro(project_id=P2, decision="n1"),
        retro(generation=2, decision="n2"),
        retro(tenant=OTHER_T, decision="n3"),
        retro(decision="n4"),
        retro(decision="n5"),
    ]
    terminals[(T, "go-tally", "n4")] = receipt(noise[3], cutoff=T0 + timedelta(days=9), id="x")
    terminals[(T, "go-tally", "n5")] = receipt(
        noise[4], cutoff=T0 + timedelta(days=9), kind="legacy_backfill"
    )
    for n in noise[:3]:
        terminals[(n.tenant_id, n.project, n.decision_id)] = receipt(
            n, cutoff=T0 + timedelta(days=9)
        )

    def lookup(t: str, proj: str, d: str) -> TerminalReceipt | None:
        return terminals.get((t, proj, d))

    closes = closes_from(scope, [*retros, *noise], lookup)
    assert [c.close_id for c in closes] == [x.terminal_receipt_id for x in retros]
    now = T0 + timedelta(days=60)
    st = status(scope, [])
    assert decays_trusted(rec, tb, r0, st, closes, now=now)
    assert not decays_trusted(rec, tb, r0, st, closes[:2], now=now)
    assert not decays_trusted(rec, tb, r0, st, None, now=now)  # unknown history
    late = ev(scope, "presented", 0, source_time=T0 + timedelta(days=30), observed_at=now)
    assert not decays_trusted(rec, tb, r0, status(scope, [late]), closes, now=now)
    with pytest.raises(UnboundLessonError):
        decays_trusted(rec, tb, None, st, closes, now=now)


# ---- JSON store ----------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> tuple[LessonStore, RetroStore, Retro]:
    retros = RetroStore(tmp_path / "retros.json")
    r = retros.write(retro())
    return LessonStore(tmp_path / "lessons.json", retros), retros, r


def test_json_bind_is_idempotent_and_never_rebinds(store) -> None:  # type: ignore[no-untyped-def]
    s, retros, r = store
    rec = lesson(r)
    tb, res = s.bind(rec, bound_at=BOUND)
    assert res == "written"
    again, res = s.bind(rec, bound_at=BOUND + timedelta(hours=1))
    assert res == "duplicate" and again == tb
    reworded = rec.model_copy(update={"fact": "Preflight failed at step test!"})
    with pytest.raises(UntrustedSourceError):
        s.bind(reworded, bound_at=BOUND)
    assert s.binding(T, str(rec.id)) == tb
    assert s.scope_of(rec, tenant_id=T) == tb.scope
    # The same lesson id taken from another candidate is a conflict.
    r2 = retros.write(
        retro(decision="d-2", lessons=[CANDIDATE.model_copy(update={"text": "Other."})])
    )
    moved = rec.model_copy(
        update={"source_id": retro_source_id(r2.id, "engineer", "preflight:test"), "fact": "Other."}
    )
    with pytest.raises(BindingConflictError):
        s.bind(moved, bound_at=BOUND)
    # A legacy name-only lesson has no binding and no scope.
    legacy = lesson(r, source_type="engineer_run", source_id="run-1")
    with pytest.raises(UnboundLessonError):
        s.scope_of(legacy, tenant_id=T)
    missing = lesson(r, source_id=retro_source_id(str(uuid4()), "engineer", "preflight:test"))
    with pytest.raises(UntrustedSourceError, match="cannot be read"):
        s.bind(missing, bound_at=BOUND)


def test_json_events_need_their_binding_presentation_and_wait_for_t2(store) -> None:  # type: ignore[no-untyped-def]
    s, _, r = store
    rec = lesson(r)
    tb, _ = s.bind(rec, bound_at=BOUND)
    scope = tb.scope
    with pytest.raises(NotAdmissibleError, match="presentation"):
        s.append(ev(scope, "cited", 5))
    p, res = s.append(ev(scope, "presented", 1))
    assert res == "written"
    _, res = s.append(ev(scope, "presented", 1, observed_at=BOUND + timedelta(hours=2)))
    assert res == "duplicate"
    with pytest.raises(NotAdmissibleError, match="presentation"):
        s.append(ev(scope, "cited", 5, run_id="run-b"))
    with pytest.raises(NotAdmissibleError, match="presentation"):
        s.append(ev(scope, "cited", 0))  # cited before it was presented
    _, res = s.append(ev(scope, "cited", 5))
    assert res == "written"
    for state in ("applied", "verified"):
        with pytest.raises(NotAdmissibleError, match="not recorded yet"):
            s.append(ev(scope, state, 9))
    with pytest.raises(NotAdmissibleError, match="before it was bound"):
        s.append(ev(scope, "presented", -60 * 24))
    # An event for another scope of the same lesson is refused.
    foreign = scope.model_copy(update={"project_id": P2})
    with pytest.raises(UnboundLessonError, match="binding"):
        s.append(ev(foreign, "presented", 2))
    unbound = scope.model_copy(update={"lesson_id": str(uuid4())})
    with pytest.raises(UnboundLessonError, match="no stored binding"):
        s.append(ev(unbound, "presented", 2))
    got = s.events(scope)
    assert [e.state for e in got] == ["presented", "cited"]
    assert status(scope, got).furthest == "cited" and not status(scope, got).invalid
    assert p in got


def test_json_tenant_scope_never_reaches_another_tenant(store) -> None:  # type: ignore[no-untyped-def]
    s, _, r = store
    rec = lesson(r)
    tb, _ = s.bind(rec, bound_at=BOUND)
    with tenant_scope(OTHER_T):
        with pytest.raises(LessonTenantScopeError):
            s.binding(T, str(rec.id))
        with pytest.raises(LessonTenantScopeError):
            s.events(tb.scope)
        with pytest.raises(LessonTenantScopeError):
            s.append(ev(tb.scope, "presented", 1))
        with pytest.raises(LessonTenantScopeError):
            s.bind(rec, bound_at=BOUND)


def test_retro_store_for_scope_lists_one_scope(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "r.json")
    a = retros.write(retro(decision="a", window=T0 + timedelta(days=7)))
    b = retros.write(retro(decision="b"))
    retros.write(retro(project_id=P2, decision="c"))
    retros.write(retro(generation=2, decision="d"))
    assert [x.id for x in retros.for_scope(T, P, 1)] == [b.id, a.id]
