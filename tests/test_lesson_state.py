"""Lesson state (company-knowledge K-5, #750)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.lessons.state import (
    DECAY_SPRINTS,
    LessonBinding,
    LessonEvent,
    LessonScope,
    TerminalClose,
    UnboundLessonError,
    active,
    bind,
    decays,
    lesson_version,
    never_decays,
    scope_for,
    status,
    visible,
)
from minions.models.learning import AgentLearningRecord

TENANT = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
GO = "59e955fb-353b-4169-809f-591698462ed3"
TS = "08bb9b05-bc60-40bc-9147-2aefc1d59301"
T0 = datetime(2026, 12, 1, tzinfo=UTC)
NOW = T0 + timedelta(days=60)
D1, D2 = str(uuid4()), str(uuid4())
O1, O2 = str(uuid4()), str(uuid4())
REV = "a" * 64
REV2 = "b" * 64


def _record(**kw: object) -> AgentLearningRecord:
    base: dict[str, object] = {
        "agent_id": "engineer@go-tally", "role": "engineer", "project": "go-tally",
        "kind": "technical", "fact": "Run go vet before tests.", "source_type": "engineer_run",
        "source_id": "run-1", "confidence": "high", "created_at": T0,
    }  # fmt: skip
    base.update(kw)
    return AgentLearningRecord.model_validate(base)


REC = _record()


def _bind(
    rec: AgentLearningRecord = REC, project: str = GO, generation: int = 1, seat: str = "engineer",
    tenant: str = TENANT,
) -> LessonBinding:  # fmt: skip
    return bind(rec, tenant_id=tenant, project_id=project, generation=generation).model_copy(
        update={"seat": seat}
    )


def _scope(rec: AgentLearningRecord | None = None, project: str = GO) -> LessonScope:
    rec = rec or REC
    return scope_for(rec, _bind(rec, project), tenant_id=TENANT, project_id=project, generation=1)


def _ev(scope: LessonScope, state: str, minutes: int, **kw: object) -> LessonEvent:
    t = T0 + timedelta(minutes=minutes)
    base: dict[str, object] = {
        "scope": scope, "state": state, "decision_id": D1, "run_id": "run-a",
        "source_time": t, "observed_at": t,
    }  # fmt: skip
    if state != "presented":
        base["order_id"] = O1
        base["order_revision"] = REV
    if state == "applied":
        base["evidence"] = "check:go-test"
    if state == "verified":
        base["evidence"] = "check_receipt:ci-123"
    base.update(kw)
    return LessonEvent.model_validate(base)


def _chain(s: LessonScope, **kw: object) -> list[LessonEvent]:
    return [_ev(s, st, i, **kw) for i, st in enumerate(("cited", "applied", "verified"), 1)]


# ---- scope comes only from a persisted binding ----------------------------------


def test_full_chain_reaches_verified() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), *_chain(s)])
    assert st.furthest == "verified" and not st.invalid


def test_a_legacy_lesson_with_no_binding_has_no_scope() -> None:
    with pytest.raises(UnboundLessonError):
        scope_for(_record(), None, tenant_id=TENANT, project_id=GO, generation=1)


@pytest.mark.parametrize(
    "binding",
    [_bind(project=TS), _bind(generation=2), _bind(seat="qa"), _bind(tenant=str(uuid4()))],
)  # fmt: skip
def test_a_lesson_cannot_be_rebound_elsewhere(binding: LessonBinding) -> None:
    """Dot #774 item 1: the same tenant's go-tally lesson is not stamped
    into another project, generation, seat or tenant."""
    with pytest.raises(UnboundLessonError):
        scope_for(REC, binding, tenant_id=TENANT, project_id=GO, generation=1)


def test_visible_needs_seat_version_and_an_active_record() -> None:
    rec = _record()
    s = _scope(rec)
    kw: dict[str, object] = {
        "tenant_id": TENANT, "project_id": GO, "generation": 1, "seat": "engineer", "now": NOW,
    }  # fmt: skip
    assert visible(s, rec, **kw)  # type: ignore[arg-type]
    assert not visible(s, rec, **(kw | {"seat": "qa"}))  # type: ignore[arg-type]
    assert not visible(s, rec, **(kw | {"project_id": TS}))  # type: ignore[arg-type]
    assert not visible(s, rec, **(kw | {"generation": 2}))  # type: ignore[arg-type]
    reworded = rec.model_copy(update={"fact": "Something else."})
    assert not visible(s, reworded, **kw)  # type: ignore[arg-type]
    superseded = rec.model_copy(update={"superseded_by": uuid4()})
    expired = rec.model_copy(update={"expires_at": NOW - timedelta(days=1)})
    assert not visible(s, superseded, **kw)  # type: ignore[arg-type]
    assert not visible(s, expired, **kw)  # type: ignore[arg-type]
    assert not active(superseded, now=NOW) and not active(expired, now=NOW)


# ---- causal keys ----------------------------------------------------------------


def test_presented_is_not_use_and_citation_is_not_application() -> None:
    s = _scope()
    assert status(s, [_ev(s, "presented", 0)]).furthest == "presented"
    st = status(s, [_ev(s, "presented", 0), _ev(s, "cited", 1)])
    assert st.furthest == "cited" and not st.applied


def test_citation_from_another_run_of_the_same_decision_is_invalid() -> None:
    """Dot #774 item 2: a retry under one decision is not the presenting prompt."""
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), _ev(s, "cited", 1, run_id="run-b")])
    assert st.furthest == "presented" and st.invalid


def test_application_under_another_decision_is_invalid() -> None:
    """Dot #774 item 2: D2/O1 does not apply or verify D1/O1's citation."""
    s = _scope()
    events = [_ev(s, "presented", 0), _ev(s, "cited", 1),
              _ev(s, "applied", 2, decision_id=D2), _ev(s, "verified", 3, decision_id=D2)]  # fmt: skip
    st = status(s, events)
    assert st.furthest == "cited" and len(st.invalid) == 2


def test_application_at_another_order_revision_is_invalid() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), _ev(s, "cited", 1),
                    _ev(s, "applied", 2, order_revision=REV2)])  # fmt: skip
    assert st.furthest == "cited" and st.invalid


def test_an_invalid_chain_leaves_a_valid_one_intact() -> None:
    s = _scope()
    events = [_ev(s, "presented", 0), *_chain(s), _ev(s, "applied", 9, order_id=O2)]
    st = status(s, events)
    assert st.furthest == "verified" and len(st.invalid) == 1


def test_other_projects_events_never_count() -> None:
    rec = _record()
    mine, other = _scope(rec), _scope(rec, project=TS)
    assert status(mine, [_ev(other, "presented", 0), *_chain(other)]).furthest is None


# ---- typed evidence and strict fields ----------------------------------------------


@pytest.mark.parametrize(
    ("state", "evidence"),
    [("applied", "invented:anything"), ("applied", "check:"), ("applied", "check_receipt:x"),
     ("verified", "check:go-test"), ("verified", "criterion:o1"), ("verified", "untyped")],
)  # fmt: skip
def test_evidence_kinds_are_closed_per_state(state: str, evidence: str) -> None:
    """Dot #774 item 3: a named check is not a passed check."""
    with pytest.raises(ValidationError):
        _ev(_scope(), state, 0, evidence=evidence)


@pytest.mark.parametrize(
    ("state", "drop"),
    [("cited", "order_id"), ("cited", "order_revision"), ("applied", "evidence"),
     ("verified", "order_revision")],
)  # fmt: skip
def test_each_state_needs_its_fields(state: str, drop: str) -> None:
    ok = _ev(_scope(), state, 0).model_dump()
    ok[drop] = None
    with pytest.raises(ValidationError):
        LessonEvent.model_validate(ok)


def test_presentation_and_citation_carry_no_order_proof() -> None:
    s = _scope()
    with pytest.raises(ValidationError):
        _ev(s, "presented", 0, order_id=O1)
    with pytest.raises(ValidationError):
        _ev(s, "cited", 0, evidence="check:x")
    naive = T0.replace(tzinfo=None)
    with pytest.raises(ValidationError):
        _ev(s, "cited", 0, source_time=naive, observed_at=naive)
    with pytest.raises(ValidationError):
        _ev(s, "cited", 0, source_time=T0 + timedelta(hours=1), observed_at=T0)


@pytest.mark.parametrize(
    "bad",
    [{"generation": True}, {"generation": "1"}, {"generation": 0},
     {"lesson_version": "unknown"}, {"lesson_version": "A" * 64}],
)  # fmt: skip
def test_scope_fields_are_strict(bad: dict[str, object]) -> None:
    """Dot #774 item 6."""
    data = _scope().model_dump() | bad
    with pytest.raises(ValidationError):
        LessonScope.model_validate(data)


def test_order_revision_must_be_a_digest() -> None:
    with pytest.raises(ValidationError):
        _ev(_scope(), "cited", 0, order_revision="unknown")


def test_reworded_lesson_is_a_new_version() -> None:
    a = _record()
    assert lesson_version(a) == lesson_version(
        a.model_copy(update={"fact": " Run go vet before tests.\r\n"})
    )
    assert lesson_version(a) != lesson_version(a.model_copy(update={"fact": "Other."}))


def test_idempotency_ignores_observation_time() -> None:
    a = _ev(_scope(), "cited", 1)
    b = a.model_copy(update={"observed_at": a.observed_at + timedelta(days=1)})
    assert a.idempotency_key == b.idempotency_key
    assert a.idempotency_key != _ev(_scope(), "cited", 1, order_id=O2).idempotency_key


# ---- decay --------------------------------------------------------------------------


def _closes(
    n: int, *, generation: int = 1, same_time: bool = False, project: str = GO,
    tenant: str = TENANT,
) -> list[TerminalClose]:  # fmt: skip
    return [
        TerminalClose(
            tenant_id=tenant,
            project_id=project,
            close_id=f"close-{i}",
            generation=generation,
            closed_at=T0 + timedelta(days=1 if same_time else 1 + 7 * i),
        )
        for i in range(n)
    ]


def test_decays_after_three_distinct_closes() -> None:
    rec = _record()
    s = _scope(rec)
    never = status(s, [])
    assert not decays(rec, s, never, _closes(DECAY_SPRINTS - 1), now=NOW)
    assert decays(rec, s, never, _closes(DECAY_SPRINTS), now=NOW)


def test_one_close_seen_three_times_is_one_close() -> None:
    """Dot #774 item 4: [t, t, t] of the same close is not three sprints."""
    rec = _record()
    s = _scope(rec)
    one = _closes(1)
    assert not decays(rec, s, status(s, []), one * 3, now=NOW)
    # Three distinct closes at the same timestamp are still three.
    assert decays(rec, s, status(s, []), _closes(3, same_time=True), now=NOW)


def test_other_generation_future_and_unknown_closes_do_not_count() -> None:
    rec = _record()
    s = _scope(rec)
    st = status(s, [])
    assert not decays(rec, s, st, _closes(5, generation=2), now=NOW)
    future = [
        TerminalClose(
            tenant_id=TENANT, project_id=GO, generation=1, close_id=f"f{i}",
            closed_at=NOW + timedelta(days=i + 1),
        )
        for i in range(5)
    ]  # fmt: skip
    assert not decays(rec, s, st, future, now=NOW)
    assert not decays(rec, s, st, None, now=NOW)


def test_presentation_resets_the_decay_count() -> None:
    rec = _record()
    s = _scope(rec)
    closes = _closes(4)
    late = closes[2].closed_at + timedelta(hours=1)
    st = status(s, [_ev(s, "presented", 0, source_time=late, observed_at=late)])
    assert not decays(rec, s, st, closes, now=NOW)


@pytest.mark.parametrize(
    "kw",
    [{"source_type": "question_override", "kind": "preference"},
     {"themes": [" Security "]}, {"themes": ["safety", "tests"]}],
)  # fmt: skip
def test_owner_corrections_and_safety_lessons_never_decay(kw: dict[str, object]) -> None:
    r = _record(**kw)
    assert never_decays(r)
    s = _scope(r)
    assert not decays(r, s, status(s, []), _closes(10), now=NOW)


def test_a_po_decision_and_a_plain_risk_lesson_can_decay() -> None:
    """Dot #774 item 5: question_decision is the PO's pattern, not the owner's."""
    for kw in ({"source_type": "question_decision", "kind": "product"},
               {"kind": "risk", "source_type": "agile_ritual"}):  # fmt: skip
        r = _record(**kw)
        s = _scope(r)
        assert not never_decays(r)
        assert decays(r, s, status(s, []), _closes(DECAY_SPRINTS), now=NOW)


def test_a_superseded_owner_lesson_is_inactive_not_immortal() -> None:
    r = _record(source_type="question_override").model_copy(update={"superseded_by": uuid4()})
    assert never_decays(r) and not active(r, now=NOW)


def test_a_lesson_version_with_a_trailing_newline_is_refused() -> None:
    """Same fix as Dot's #773 round 2 item 1: one spelling per digest."""
    scope = _scope()
    with pytest.raises(ValidationError):
        LessonScope.model_validate(
            scope.model_dump() | {"lesson_version": scope.lesson_version + "\n"}
        )


# ---- Dot #774 round 2 items 2 and 3 ----------------------------------------------


def test_closes_of_another_project_or_tenant_never_decay_a_lesson() -> None:
    s = _scope(REC)
    st = status(s, [])
    assert not decays(REC, s, st, _closes(5, project=TS), now=NOW)
    assert not decays(REC, s, st, _closes(5, tenant=str(uuid4())), now=NOW)


def test_decay_refuses_another_lessons_status_or_record() -> None:
    mine = _scope(REC)
    other_rec = _record(fact="Pin the Go toolchain.")
    other = _scope(other_rec)
    with pytest.raises(UnboundLessonError):
        decays(REC, mine, status(other, []), _closes(3), now=NOW)
    with pytest.raises(UnboundLessonError):
        decays(other_rec, mine, status(mine, []), _closes(3), now=NOW)


def test_another_lessons_binding_is_refused() -> None:
    other = _record(fact="Pin the Go toolchain.")
    with pytest.raises(UnboundLessonError, match="another lesson"):
        scope_for(REC, _bind(other), tenant_id=TENANT, project_id=GO, generation=1)


def test_changed_provenance_is_a_new_version_and_loses_its_binding() -> None:
    """Turning an engineer-run lesson into an owner override after the fact
    does not keep its scope or gain never-decay protection."""
    binding = _bind(REC)
    changed = REC.model_copy(update={"source_type": "question_override"})
    assert lesson_version(changed) != lesson_version(REC)
    with pytest.raises(UnboundLessonError, match="changed"):
        scope_for(changed, binding, tenant_id=TENANT, project_id=GO, generation=1)
    with pytest.raises(UnboundLessonError):
        decays(changed, _scope(REC), status(_scope(REC), []), _closes(3), now=NOW)


def test_a_close_needs_its_scope_and_a_timezone() -> None:
    ok = _closes(1)[0].model_dump()
    for bad in ({"project_id": "go-tally"}, {"generation": True},
                {"closed_at": NOW.replace(tzinfo=None)}):  # fmt: skip
        with pytest.raises(ValidationError):
            TerminalClose.model_validate(ok | bad)
