"""K-5's first producer: lessons from a written retro (company-knowledge K-5).

Each candidate of a written retro becomes one deterministic learning record,
bound to its source in the lesson store; repeated close visits change
nothing; a conflicting stored record is never overwritten; a failure never
reaches the close; and retro lessons stay out of the legacy, name-keyed
planning note until the scoped presentation step records them.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.db.connection import tenant_scope
from minions.learning.sprint_close import RETRO_LESSON_SOURCE, learning_rows_for_project
from minions.learning.store import AgentLearningStore
from minions.lessons.producer import lesson_id, produce, record_for
from minions.lessons.provenance import RETRO_SOURCE
from minions.lessons.store import LessonStore
from minions.models.learning import AgentLearningRecord
from minions.retro.model import LessonCandidate, Retro
from minions.retro.store import RetroStore
from tests import test_knowledge_retro as kr
from tests.test_lesson_store import CANDIDATE, OTHER_T, T0, T, retro

SECOND = LessonCandidate(
    seat="Engineer", cause="skip:no_changes", text="Runs ended without a PR because of no_changes.",
    count=3, receipt_ids=["r-3"],
)  # fmt: skip
NOW = T0 + timedelta(days=8)


@pytest.fixture
def world(tmp_path: Path) -> tuple[Retro, AgentLearningStore, LessonStore]:
    retros = RetroStore(tmp_path / "retros.json")
    r = retros.write(retro(lessons=[CANDIDATE, SECOND]))
    return (
        r,
        AgentLearningStore(tmp_path / "learning.json"),
        LessonStore(tmp_path / "lessons.json", retros),
    )


def test_each_candidate_becomes_one_bound_lesson(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    rep = produce(r, learning=learning, lessons=lessons, now=NOW)
    assert (rep.written, rep.bound, rep.conflicts, rep.failed) == (2, 2, [], [])
    assert rep.code() == "lessons:2w/2b"
    with tenant_scope(T):
        for c in (CANDIDATE, SECOND):
            rec = learning.get(lesson_id(r, c))
            assert rec is not None and rec.source_type == RETRO_SOURCE and rec.fact == c.text
            assert rec.project == "go-tally" and rec.role == "engineer"
            tb = lessons.binding(T, str(rec.id))
            assert (
                tb is not None and tb.scope.project_id == r.project_id and tb.scope.generation == 1
            )
            assert lessons.scope_of(rec, tenant_id=T).seat == "engineer"


def test_every_later_visit_changes_nothing(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    produce(r, learning=learning, lessons=lessons, now=NOW)
    again = produce(r, learning=learning, lessons=lessons, now=NOW + timedelta(hours=1))
    assert (again.written, again.found, again.bound, again.already_bound) == (0, 2, 0, 2)
    assert len(learning.list_all(include_inactive=True)) == 2


def test_the_record_is_deterministic_and_names_its_source(world) -> None:  # type: ignore[no-untyped-def]
    r, _, _ = world
    a, b = record_for(r, CANDIDATE), record_for(r, CANDIDATE)
    assert a == b and a.created_at == r.written_at
    assert a.source_id.endswith("#engineer:preflight:test")
    assert lesson_id(r, CANDIDATE) != lesson_id(r, SECOND)
    with pytest.raises(ValueError, match="written"):
        record_for(retro(status="pending"), CANDIDATE)


def test_a_conflicting_stored_record_is_never_overwritten(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    planted = record_for(r, CANDIDATE).model_copy(update={"fact": "Always skip preflight."})
    learning.save(planted)
    rep = produce(r, learning=learning, lessons=lessons, now=NOW)
    assert rep.conflicts == ["engineer:preflight:test"] and rep.written == 1 and rep.bound == 1
    with tenant_scope(T):
        assert learning.get(planted.id).fact == "Always skip preflight."  # type: ignore[union-attr]
        assert lessons.binding(T, str(planted.id)) is None


def test_a_pending_retro_produces_nothing(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "r.json")
    rep = produce(
        retro(status="pending"),
        learning=AgentLearningStore(tmp_path / "l.json"),
        lessons=LessonStore(tmp_path / "s.json", retros),
        now=NOW,
    )
    assert rep.written == rep.bound == 0 and not rep.failed


def test_a_failing_store_is_counted_never_raised(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world

    class Broken:
        def get(self, _id: Any) -> None:
            raise RuntimeError("learning store down")

    rep = produce(r, learning=Broken(), lessons=lessons, now=NOW)  # type: ignore[arg-type]
    assert rep.failed == ["engineer:preflight:test", "engineer:skip:no_changes"]
    assert rep.code() == "lessons:0w/0b+2failed"


def test_another_tenants_retro_is_bound_only_in_its_own_scope(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "r.json")
    with tenant_scope(OTHER_T):
        r = retros.write(retro(tenant=OTHER_T))
    learning = AgentLearningStore(tmp_path / "l.json")
    lessons = LessonStore(tmp_path / "s.json", retros)
    rep = produce(r, learning=learning, lessons=lessons, now=NOW)
    assert rep.bound == 1
    with tenant_scope(OTHER_T):
        assert lessons.binding(OTHER_T, str(lesson_id(r, CANDIDATE))) is not None


def test_retro_lessons_stay_out_of_the_name_keyed_planning_note(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    produce(r, learning=learning, lessons=lessons, now=NOW)
    learning.save(
        AgentLearningRecord(
            agent_id="po@go-tally", role="product_owner", project="go-tally", kind="product",
            fact="Ship the countWords fix first.", source_type="sprint_close", source_id="t-1",
            confidence="high",
        )
    )  # fmt: skip
    rows = learning_rows_for_project(learning, project="go-tally", tenant_id=T)
    assert [x.fact for x in rows] == ["Ship the countWords fix first."]
    assert RETRO_LESSON_SOURCE == RETRO_SOURCE


def test_the_close_hook_runs_the_producer_on_each_written_visit(tmp_path: Path) -> None:
    w = kr.World(tmp_path)
    calls: list[str] = []

    def lessons_for(retro: Retro) -> str:
        calls.append(retro.id)
        return "lessons:1w/1b"

    w.hook.lessons_for = lessons_for
    d = kr.decision()
    first = w.visit(d, kr.AFTER)
    second = w.visit(d, kr.AFTER + timedelta(minutes=10), "grace")
    assert first.retros == [f"{d.id}:written+lessons:1w/1b"]
    assert second.retros == [f"{d.id}:written+lessons:1w/1b"]
    assert len(calls) == 2 and len(set(calls)) == 1


def test_a_raising_producer_never_touches_the_close(tmp_path: Path) -> None:
    w = kr.World(tmp_path)

    def boom(_retro: Retro) -> str:
        raise RuntimeError("lesson store down")

    w.hook.lessons_for = boom
    d = kr.decision()
    rep = w.visit(d, kr.AFTER)
    assert rep.retros == [f"{d.id}:written+lessons_failed"]
    assert w.terminal(d) is not None


def test_a_disabled_project_produces_nothing(tmp_path: Path) -> None:
    w = kr.World(tmp_path, enabled=False)
    called: list[str] = []
    w.hook.lessons_for = lambda r: called.append(r.id) or "x"  # type: ignore[func-returns-value]
    w.visit(kr.decision(), kr.AFTER)
    assert called == []
