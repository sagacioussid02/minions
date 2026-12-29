"""Lesson state (company-knowledge K-5, #750)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.lessons.state import (
    DECAY_SPRINTS,
    LessonEvent,
    LessonScope,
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
D1, D2 = str(uuid4()), str(uuid4())
O1, O2 = str(uuid4()), str(uuid4())


def _record(**kw: object) -> AgentLearningRecord:
    base: dict[str, object] = {
        "agent_id": "engineer@go-tally", "role": "engineer", "project": "go-tally",
        "kind": "technical", "fact": "Run go vet before tests.", "source_type": "engineer_run",
        "source_id": "run-1", "confidence": "high", "created_at": T0,
    }  # fmt: skip
    base.update(kw)
    return AgentLearningRecord.model_validate(base)


def _scope(rec: AgentLearningRecord | None = None, project: str = GO) -> LessonScope:
    return scope_for(
        rec or _record(), tenant_id=TENANT, project_id=project, generation=1,
        stored_tenant_id=TENANT,
    )  # fmt: skip


def _ev(scope: LessonScope, state: str, minutes: int, **kw: object) -> LessonEvent:
    t = T0 + timedelta(minutes=minutes)
    base: dict[str, object] = {
        "scope": scope, "state": state, "decision_id": D1, "source_time": t, "observed_at": t,
    }  # fmt: skip
    if state == "presented":
        base["run_id"] = "run-a"
    else:
        base["order_id"] = O1
    if state in ("applied", "verified"):
        base["evidence"] = "check:go-test"
    base.update(kw)
    return LessonEvent.model_validate(base)


def test_full_chain_reaches_verified() -> None:
    s = _scope()
    events = [_ev(s, "presented", 0), _ev(s, "cited", 1), _ev(s, "applied", 2),
              _ev(s, "verified", 3)]  # fmt: skip
    st = status(s, events)
    assert st.furthest == "verified" and not st.invalid
    assert st.cited_by == st.applied_by == st.verified_by == {O1}


def test_presented_is_not_use() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0)])
    assert st.furthest == "presented"
    assert not st.cited_by and not st.applied_by


def test_citation_is_not_application() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), _ev(s, "cited", 1)])
    assert st.furthest == "cited" and not st.applied_by


def test_cited_without_presentation_is_invalid() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0, decision_id=D2), _ev(s, "cited", 1)])
    assert st.furthest == "presented" and st.invalid


def test_applied_without_citation_is_invalid() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), _ev(s, "cited", 1), _ev(s, "applied", 2, order_id=O2)])
    assert st.applied_by == set() and st.invalid


def test_verified_without_application_is_invalid() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), _ev(s, "cited", 1), _ev(s, "verified", 2)])
    assert st.furthest == "cited" and st.invalid


def test_application_before_citation_in_time_is_invalid() -> None:
    s = _scope()
    st = status(s, [_ev(s, "presented", 0), _ev(s, "applied", 1), _ev(s, "cited", 2)])
    assert st.applied_by == set() and st.invalid


def test_other_projects_events_never_count() -> None:
    rec = _record()
    mine, other = _scope(rec), _scope(rec, project=TS)
    events = [_ev(other, "presented", 0), _ev(other, "cited", 1), _ev(other, "applied", 2)]
    assert status(mine, events).furthest is None


def test_same_name_other_project_is_not_visible() -> None:
    s = _scope()
    assert visible(s, tenant_id=TENANT, project_id=GO, generation=1)
    assert not visible(s, tenant_id=TENANT, project_id=TS, generation=1)
    assert not visible(s, tenant_id=TENANT, project_id=GO, generation=2)
    assert not visible(s, tenant_id=str(uuid4()), project_id=GO, generation=1)


def test_reworded_lesson_is_a_new_version() -> None:
    a = _record()
    assert lesson_version(a) == lesson_version(
        a.model_copy(update={"fact": " Run go vet before tests.\r\n"})
    )
    b = a.model_copy(update={"fact": "Run go vet after tests."})
    assert lesson_version(a) != lesson_version(b)
    sa, sb = _scope(a), _scope(b)
    assert status(sb, [_ev(sa, "presented", 0)]).furthest is None


def test_scope_refuses_projectless_and_foreign_tenant() -> None:
    with pytest.raises(ValueError, match="no project"):
        _scope(_record(project=None))
    for stored in (None, str(uuid4())):
        with pytest.raises(ValueError, match="another tenant"):
            scope_for(
                _record(), tenant_id=TENANT, project_id=GO, generation=1,
                stored_tenant_id=stored,
            )  # fmt: skip


@pytest.mark.parametrize(
    ("state", "drop"),
    [("presented", "run_id"), ("cited", "order_id"), ("applied", "evidence"),
     ("verified", "evidence"), ("applied", "order_id")],
)  # fmt: skip
def test_each_state_needs_its_fields(state: str, drop: str) -> None:
    s = _scope()
    ok = _ev(s, state, 0).model_dump()
    ok[drop] = None
    with pytest.raises(ValidationError):
        LessonEvent.model_validate(ok)


def test_presentation_names_no_order_and_times_are_aware() -> None:
    s = _scope()
    with pytest.raises(ValidationError):
        _ev(s, "presented", 0, order_id=O1)
    naive = T0.replace(tzinfo=None)
    with pytest.raises(ValidationError):
        _ev(s, "cited", 0, source_time=naive, observed_at=naive)
    with pytest.raises(ValidationError):
        _ev(s, "cited", 0, source_time=T0 + timedelta(hours=1), observed_at=T0)
    with pytest.raises(ValidationError):
        _ev(s, "applied", 0, evidence="untyped")


def test_idempotency_ignores_observation_time() -> None:
    s = _scope()
    a = _ev(s, "cited", 1)
    b = a.model_copy(update={"observed_at": a.observed_at + timedelta(days=1)})
    assert a.idempotency_key == b.idempotency_key
    assert a.idempotency_key != _ev(s, "cited", 1, order_id=O2).idempotency_key


def _closed(n: int, start_days: int = 1) -> list[datetime]:
    return [T0 + timedelta(days=start_days + 7 * i) for i in range(n)]


def test_decays_after_three_closed_sprints_without_presentation() -> None:
    rec = _record()
    s = _scope(rec)
    never = status(s, [])
    assert not decays(rec, never, _closed(DECAY_SPRINTS - 1))
    assert decays(rec, never, _closed(DECAY_SPRINTS))


def test_presentation_resets_decay_clock() -> None:
    rec = _record()
    s = _scope(rec)
    closed = _closed(4)
    late = closed[2] + timedelta(hours=1)
    st = status(s, [_ev(s, "presented", 0, source_time=late, observed_at=late)])
    assert not decays(rec, st, closed)


@pytest.mark.parametrize(
    "rec",
    [
        {"source_type": "question_decision", "kind": "product"},
        {"themes": ["Security"]},
        {"themes": ["safety", "tests"]},
    ],
)
def test_owner_and_safety_lessons_never_decay(rec: dict[str, object]) -> None:
    r = _record(**rec)
    assert never_decays(r)
    assert not decays(r, status(_scope(r), []), _closed(10))


def test_ordinary_risk_lesson_still_decays() -> None:
    r = _record(kind="risk", source_type="agile_ritual")
    assert not never_decays(r)
    assert decays(r, status(_scope(r), []), _closed(DECAY_SPRINTS))
