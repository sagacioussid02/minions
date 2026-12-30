"""Lesson bindings, events and closes (company-knowledge K-5 step 2, #750)."""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.db.connection import tenant_scope
from minions.lessons.provenance import (
    ClosePin,
    TrustedBinding,
    UntrustedSourceError,
    bind_from_retro,
    candidate_revision,
    candidate_seat,
    check_source,
    close_pin,
    closes_from,
    decays_trusted,
    lesson_uuid,
    parse_retro_source_id,
    retro_source_id,
    verify_binding,
)
from minions.lessons.state import LessonEvent, LessonScope, UnboundLessonError, status
from minions.lessons.store import (
    InvalidHistoryError,
    LessonStore,
    LessonTenantScopeError,
    NotAdmissibleError,
)
from minions.models.learning import AgentLearningRecord
from minions.retro.model import LessonCandidate, Retro, retro_id
from minions.retro.store import RetroScopeError, RetroStore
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
    # #815 r3: a candidate's lesson has one deterministic id.
    base.setdefault("id", lesson_uuid(str(base["source_id"])))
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


def pin(r: Retro, **kw: object) -> ClosePin:
    base: dict[str, object] = {
        "tenant_id": r.tenant_id, "project_id": r.project_id, "project": r.project,
        "generation": r.generation, "decision_id": r.decision_id, "window_start": r.window_start,
        "window_end": r.window_start + timedelta(days=7),
    }  # fmt: skip
    base.update(kw)
    return ClosePin.model_validate(base)


def test_closes_are_pinned_scoped_terminal_receipts_and_decay_uses_them() -> None:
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
    pins = {x.decision_id: pin(x) for x in retros}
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
    for n in noise:
        pins[n.decision_id] = pin(n)
    for n in noise[:3]:
        terminals[(n.tenant_id, n.project, n.decision_id)] = receipt(
            n, cutoff=T0 + timedelta(days=9)
        )

    def lookup(t: str, proj: str, d: str) -> TerminalReceipt | None:
        return terminals.get((t, proj, d))

    closes = closes_from(scope, [*retros, *noise], lookup, pins.get)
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
    # No decision pin: history unknown for that close, never a name-only proof.
    assert closes_from(scope, retros, lookup, lambda _d: None) == []


def test_name_only_receipts_are_refused_across_siblings_generations_and_windows() -> None:
    """Dot #788 hold 3: the terminal receipt id is keyed by tenant, display
    name and decision, so a retro of a sibling project or a later generation
    with the same name and decision, or a wrong window, must not borrow it."""
    real = retro(decision="d1", window=T0 + timedelta(days=7))
    real_receipt = receipt(real, cutoff=T0 + timedelta(days=14))
    terminals = {(T, "go-tally", "d1"): real_receipt}
    real_pin = pin(real)

    def lookup(t: str, proj: str, d: str) -> TerminalReceipt | None:
        return terminals.get((t, proj, d))

    sib = retro(project_id=P2, decision="d1", window=T0 + timedelta(days=21))
    gen2 = retro(generation=2, decision="d1", window=T0 + timedelta(days=21))
    sib_scope = bind_from_retro(lesson(sib), sib, bound_at=BOUND + timedelta(days=30)).scope
    gen2_scope = bind_from_retro(lesson(gen2), gen2, bound_at=BOUND + timedelta(days=30)).scope
    assert closes_from(sib_scope, [sib], lookup, {"d1": real_pin}.get) == []
    assert closes_from(gen2_scope, [gen2], lookup, {"d1": real_pin}.get) == []
    scope = bind_from_retro(lesson(real), real, bound_at=BOUND + timedelta(days=30)).scope
    # The genuine historical close counts.
    assert [c.close_id for c in closes_from(scope, [real], lookup, {"d1": real_pin}.get)] == [
        real_receipt.id
    ]
    # Wrong window: the retro's window is not the one frozen at approval.
    moved = pin(real, window_start=T0, window_end=T0 + timedelta(days=7))
    assert closes_from(scope, [real], lookup, {"d1": moved}.get) == []
    # A receipt cut off before its window started.
    terminals[(T, "go-tally", "d1")] = receipt(real, cutoff=T0 + timedelta(days=6))
    assert closes_from(scope, [real], lookup, {"d1": real_pin}.get) == []
    terminals[(T, "go-tally", "d1")] = real_receipt
    # Two retros of the scope claiming one receipt: ambiguous, neither counts.
    twin = retro(decision="d1", window=T0 + timedelta(days=7), project="go-tally")
    twin = twin.model_copy(update={"window_start": T0 + timedelta(days=7)})
    other = retro(decision="d9", window=T0 + timedelta(days=28)).model_copy(
        update={"terminal_receipt_id": real_receipt.id}
    )
    assert closes_from(scope, [twin, other], lookup, {"d1": real_pin}.get) == []


def test_close_needs_the_exact_window_end_name_and_receipt_id() -> None:
    """Dot #788 r2 item 1: the close pass sets cutoff to the frozen window's
    end and keys the receipt by the decision's own project name."""
    real = retro(decision="d1", window=T0 + timedelta(days=7))
    p = pin(real)
    scope = bind_from_retro(lesson(real), real, bound_at=BOUND + timedelta(days=30)).scope
    terminals: dict[tuple[str, str, str], TerminalReceipt] = {}

    def lookup(t: str, proj: str, d: str) -> TerminalReceipt | None:
        return terminals.get((t, proj, d))

    for cutoff in (real.window_start + timedelta(hours=1), p.window_end + timedelta(days=20)):
        terminals[(T, "go-tally", "d1")] = receipt(real, cutoff=cutoff)
        assert closes_from(scope, [real], lookup, {"d1": p}.get) == []
    terminals[(T, "go-tally", "d1")] = receipt(real, cutoff=p.window_end)
    assert len(closes_from(scope, [real], lookup, {"d1": p}.get)) == 1
    # An alternate display name with its own receipt, under the same canonical
    # pin: the decision's own name is go-tally, so neither counts.
    alt = retro(decision="d1", window=T0 + timedelta(days=7), project="go-tally-old")
    terminals[(T, "go-tally-old", "d1")] = receipt(alt, cutoff=p.window_end)
    assert closes_from(scope, [alt], lookup, {"d1": p}.get) == []
    # A receipt whose id is not the one the close pass gives.
    terminals[(T, "go-tally", "d1")] = receipt(real, cutoff=p.window_end, id="other-id")
    forged = real.model_copy(update={"terminal_receipt_id": "other-id"})
    assert closes_from(scope, [forged], lookup, {"d1": p}.get) == []


def test_close_pin_comes_from_the_decision() -> None:
    from types import SimpleNamespace

    from minions.sprint_audit.close_pass import FROZEN_END_KEY, FROZEN_START_KEY

    class Decision(SimpleNamespace):
        __pydantic_extra__: dict[str, object]

    start, end = T0, T0 + timedelta(days=7)
    stamp = {"enabled": True, "tenant_id": T, "project_id": P, "generation": 1}
    d = Decision(
        id="d1", tenant_id=T, project="go-tally", structured_plan=SimpleNamespace(knowledge=stamp),
        __pydantic_extra__={FROZEN_START_KEY: start.isoformat(), FROZEN_END_KEY: end.isoformat()},
    )  # fmt: skip
    got = close_pin(d)
    assert got is not None
    assert (got.project_id, got.project, got.generation, got.window_end) == (P, "go-tally", 1, end)
    for bad in (
        {**stamp, "enabled": False},
        {**stamp, "enabled": "false"},
        {**stamp, "enabled": 1},
        {**stamp, "tenant_id": OTHER_T},
        {**stamp, "generation": None},
        {**stamp, "generation": True},
    ):
        d.structured_plan = SimpleNamespace(knowledge=bad)
        assert close_pin(d) is None
    d.structured_plan = SimpleNamespace(knowledge=stamp)
    d.__pydantic_extra__ = {}
    assert close_pin(d) is None


# ---- role casing (#818) ---------------------------------------------------------

CAPITAL_CANDIDATE = LessonCandidate(
    seat="Engineer", cause="preflight:test", text="Preflight failed at step test.",
    count=2, receipt_ids=["r-2", "r-1"],
)  # fmt: skip


def capital_lesson(r: Retro, **kw: object) -> AgentLearningRecord:
    """A lesson whose record keeps the role's own casing, taken from a retro
    candidate recorded as ``Engineer``. Its source id is the canonical one,
    as the producer writes it (#815 strict identity)."""
    base: dict[str, object] = {"role": "Engineer"}
    base.update(kw)
    return lesson(r, **base)


ALIAS = "#Engineer:preflight:test"  # the role-cased spelling of the source id


def test_capitalized_role_binds_under_the_canonical_seat() -> None:
    r = retro(lessons=[CAPITAL_CANDIDATE])
    canonical = retro_source_id(r.id, "Engineer", "preflight:test")
    assert canonical == retro_source_id(r.id, "engineer", "preflight:test")
    assert parse_retro_source_id(canonical) == (r.id, "engineer", "preflight:test")
    rec = capital_lesson(r)
    tb = bind_from_retro(rec, r, bound_at=BOUND)
    assert tb.binding.seat == "engineer"
    assert tb.source_item == "engineer:preflight:test"
    # The same candidate with the role in lowercase on the record is the
    # same binding and revision: the candidate's casing is data, not identity.
    canon = bind_from_retro(lesson(r), r, bound_at=BOUND)
    assert canon.binding.seat == tb.binding.seat
    assert canon.source_item == tb.source_item
    assert canon.source_revision == tb.source_revision
    assert verify_binding(rec, tb, r) == tb.scope


def test_role_cased_source_id_is_refused_not_aliased() -> None:
    # #815 x #828: the role-cased spelling of the source id is another
    # identity, refused at parse and at bind, with its own id or with the
    # canonical lesson's id.
    r = retro(lessons=[CAPITAL_CANDIDATE])
    alias = f"{r.id}{ALIAS}"
    with pytest.raises(UntrustedSourceError):
        parse_retro_source_id(alias)
    canonical_id = lesson_uuid(retro_source_id(r.id, "engineer", "preflight:test"))
    for rec in (
        capital_lesson(r, source_id=alias),
        capital_lesson(r, source_id=alias, id=canonical_id),
    ):
        with pytest.raises((UntrustedSourceError, UnboundLessonError)):
            bind_from_retro(rec, r, bound_at=BOUND)


def test_candidate_revision_never_depends_on_the_seat_casing() -> None:
    # #815 r5 (Dot): #828 hashes the candidate's canonical seat; a binding
    # written under that rule must still verify here, and the other way round.
    lower = CAPITAL_CANDIDATE.model_copy(update={"seat": "engineer"})
    r_cap = retro(lessons=[CAPITAL_CANDIDATE])
    r_low = retro(lessons=[lower])
    assert r_cap.id == r_low.id
    assert candidate_revision(r_cap, CAPITAL_CANDIDATE) == candidate_revision(r_low, lower)
    tb_cap = bind_from_retro(capital_lesson(r_cap), r_cap, bound_at=BOUND)
    tb_low = bind_from_retro(lesson(r_low), r_low, bound_at=BOUND)
    assert tb_cap.source_revision == tb_low.source_revision
    assert verify_binding(lesson(r_low), tb_cap, r_low) == tb_cap.scope
    assert verify_binding(capital_lesson(r_cap), tb_low, r_cap) == tb_low.scope


@pytest.mark.parametrize(
    ("seat", "readable"),
    [
        ("engineer", True),
        ("Engineer", True),
        (" Engineer ", True),  # plain spaces: Python strip == Postgres btrim
        ("\tEngineer\t", False),  # btrim keeps tabs: the stores would disagree
        ("Engineer\n", False),
        ("Eng\u00efneer", False),  # non-ASCII folding is collation-dependent
    ],
)
def test_a_candidate_seat_binds_only_where_both_stores_read_it_alike(
    seat: str, readable: bool
) -> None:
    c = CAPITAL_CANDIDATE.model_copy(update={"seat": seat})
    r = retro(lessons=[c])
    assert (candidate_seat(seat) == "engineer") is readable
    rec = capital_lesson(r)
    if readable:
        assert bind_from_retro(rec, r, bound_at=BOUND).binding.seat == "engineer"
    else:
        with pytest.raises(UntrustedSourceError):
            bind_from_retro(rec, r, bound_at=BOUND)


def test_json_capitalized_role_round_trips(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "retros.json")
    r = retros.write(retro(lessons=[CAPITAL_CANDIDATE]))
    s = LessonStore(tmp_path / "lessons.json", retros)
    rec = capital_lesson(r)
    with tenant_scope(T):
        tb, res = s.bind(rec, bound_at=BOUND)
        assert res == "written" and tb.binding.seat == "engineer"
        again, res = s.bind(rec, bound_at=BOUND + timedelta(hours=1))
        assert res == "duplicate" and again == tb
        assert s.binding(T, str(rec.id)) == tb
        # A lookup whose record spells the role in another casing finds it.
        shouting = rec.model_copy(update={"role": "ENGINEER"})
        assert s.scope_of(shouting, tenant_id=T) == tb.scope
        scope = s.scope_of(rec, tenant_id=T)
        presented = ev(scope, "presented", 10)
        got, res = s.append(presented)
        assert res == "written" and got == presented
        assert s.events(scope) == [presented]
        # The role-cased alias of the same candidate never binds.
        alias = capital_lesson(r, source_id=f"{r.id}{ALIAS}")
        with pytest.raises((UntrustedSourceError, UnboundLessonError)):
            s.bind(alias, bound_at=BOUND)
        assert s.binding(T, str(alias.id)) is None


# ---- JSON store ----------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> tuple[LessonStore, RetroStore, Retro]:
    retros = RetroStore(tmp_path / "retros.json")
    r = retros.write(retro())
    return LessonStore(tmp_path / "lessons.json", retros), retros, r


def test_json_bind_is_idempotent_and_never_rebinds(store) -> None:  # type: ignore[no-untyped-def]
    s, retros, r = store
    rec = lesson(r)
    with tenant_scope(T):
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
            update={
                "source_id": retro_source_id(r2.id, "engineer", "preflight:test"),
                "fact": "Other.",
            }
        )
        # #815 r3: refused before the store looks, since the id is not the
        # other candidate's deterministic id.
        with pytest.raises(UntrustedSourceError, match="deterministic id"):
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
    with tenant_scope(T):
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


def _inject(s: LessonStore, e: LessonEvent) -> None:
    """Write a row as if someone bypassed the store."""
    data = json.loads(s.path.read_text())
    key = f"{e.scope.tenant_id}:{e.scope.lesson_id}"
    data["events"].setdefault(key, {})[e.idempotency_key] = e.model_dump(mode="json")
    s.path.write_text(json.dumps(data))


def test_json_stored_history_is_validated_not_projected(store) -> None:  # type: ignore[no-untyped-def]
    """Dot #788 hold 1: valid-looking applied/verified rows, or a citation
    without its presentation, written around the store, are refused on read
    and block further appends; they never read as progress."""
    s, _, r = store
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = s.bind(rec, bound_at=BOUND)
        scope = tb.scope
        s.append(ev(scope, "presented", 1))
        s.append(ev(scope, "cited", 2))
    for state in ("applied", "verified"):
        before = s.path.read_text()
        _inject(s, ev(scope, state, 3 if state == "applied" else 4))
        with tenant_scope(T):
            with pytest.raises(InvalidHistoryError, match="no T-2 evidence"):
                s.events(scope)
            with pytest.raises(InvalidHistoryError):
                s.append(ev(scope, "presented", 9))
        s.path.write_text(before)
    _inject(s, ev(scope, "cited", 5, run_id="run-z"))
    with tenant_scope(T), pytest.raises(InvalidHistoryError, match="never presented"):
        s.events(scope)


def test_json_persisted_chronology_matches_the_append_rule(store) -> None:  # type: ignore[no-untyped-def]
    """Dot #788 r2 item 2: a use before the binding, injected around the
    store, is refused on read and blocks appends, as append would."""
    s, _, r = store
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = s.bind(rec, bound_at=BOUND)
        s.append(ev(tb.scope, "presented", 1))
    _inject(s, ev(tb.scope, "presented", -60 * 24))
    with tenant_scope(T):
        with pytest.raises(InvalidHistoryError, match="predates"):
            s.events(tb.scope)
        with pytest.raises(InvalidHistoryError, match="predates"):
            s.append(ev(tb.scope, "presented", 2))
        # Asking with another scope of the lesson is refused, not filtered.
        with pytest.raises(UnboundLessonError):
            s.events(tb.scope.model_copy(update={"seat": "reviewer"}))


def test_a_binding_made_before_its_retro_was_written_is_refused() -> None:
    r = retro()
    tb = bind_from_retro(lesson(r), r, bound_at=BOUND)
    early = tb.model_copy(update={"bound_at": r.written_at - timedelta(minutes=1)})  # type: ignore[operator]
    with pytest.raises(UnboundLessonError, match="written after"):
        check_source(early, r)
    assert check_source(tb, r) == r


def test_json_source_is_rechecked_on_read_and_append(store) -> None:  # type: ignore[no-untyped-def]
    s, retros, r = store
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = s.bind(rec, bound_at=BOUND)
        s.append(ev(tb.scope, "presented", 1))
    data = json.loads(retros.path.read_text())
    data["retros"][r.id]["lessons"][0]["receipt_ids"] = ["forged"]
    retros.path.write_text(json.dumps(data))
    with tenant_scope(T):
        for call in (
            lambda: s.binding(T, str(rec.id)),
            lambda: s.events(tb.scope),
            lambda: s.append(ev(tb.scope, "presented", 2)),
            lambda: s.scope_of(rec, tenant_id=T),
        ):
            with pytest.raises(UnboundLessonError, match="source"):
                call()


def test_json_needs_the_active_tenant_scope(store) -> None:  # type: ignore[no-untyped-def]
    """Dot #788 hold 2: a tenant id the caller passes is not authorization."""
    s, retros, r = store
    rec = lesson(r)
    with tenant_scope(T):
        tb, _ = s.bind(rec, bound_at=BOUND)
    for scope_of in (None, OTHER_T):
        ctx = tenant_scope(scope_of) if scope_of else contextlib.nullcontext()
        with ctx:
            for call in (
                lambda: s.bind(rec, bound_at=BOUND),
                lambda: s.binding(T, str(rec.id)),
                lambda: s.scope_of(rec, tenant_id=T),
                lambda: s.append(ev(tb.scope, "presented", 1)),
                lambda: s.events(tb.scope),
            ):
                with pytest.raises(LessonTenantScopeError):
                    call()
            with pytest.raises(RetroScopeError):
                retros.for_scope(T, P, 1)


def test_retro_store_for_scope_lists_one_scope_in_its_own_scope(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "r.json")
    a = retros.write(retro(decision="a", window=T0 + timedelta(days=7)))
    b = retros.write(retro(decision="b"))
    retros.write(retro(project_id=P2, decision="c"))
    retros.write(retro(generation=2, decision="d"))
    retros.write(retro(tenant=OTHER_T, decision="e"))
    with tenant_scope(T):
        assert [x.id for x in retros.for_scope(T, P, 1)] == [b.id, a.id]
        with pytest.raises(RetroScopeError):
            retros.for_scope(OTHER_T, P, 1)
    with pytest.raises(RetroScopeError):
        retros.for_scope(T, P, 1)
