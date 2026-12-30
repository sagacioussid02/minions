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
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.learning.sprint_close import RETRO_LESSON_SOURCE, learning_rows_for_project
from minions.learning.store import AgentLearningStore
from minions.lessons.producer import PRODUCE_FOR, lesson_id, produce, record_for
from minions.lessons.provenance import RETRO_SOURCE, UntrustedSourceError, lesson_uuid
from minions.lessons.state import UnboundLessonError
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


def run(r: Retro, learning: Any, lessons: Any, now: Any = NOW):  # type: ignore[no-untyped-def]
    """Produce as the close hook does: inside the close's own tenant scope."""
    with tenant_scope(T):
        return produce(r, learning=learning, lessons=lessons, retros=lessons.retros, now=now)


def test_each_candidate_becomes_one_bound_lesson(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    rep = run(r, learning, lessons)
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


def test_a_seat_the_stores_read_differently_writes_no_lesson(tmp_path: Path) -> None:
    # #815 r5: the tab-padded candidate is reported failed and leaves no
    # learning record behind; the plain candidate is still produced.
    tab = SECOND.model_copy(update={"seat": "\tEngineer\t"})
    retros = RetroStore(tmp_path / "retros.json")
    r = retros.write(retro(lessons=[CANDIDATE, tab]))
    learning = AgentLearningStore(tmp_path / "learning.json")
    lessons = LessonStore(tmp_path / "lessons.json", retros)
    rep = run(r, learning, lessons)
    assert (rep.written, rep.bound) == (1, 1) and len(rep.failed) == 1
    with tenant_scope(T):
        assert learning.get(lesson_id(r, tab)) is None
        assert learning.get(lesson_id(r, CANDIDATE)) is not None


def test_every_later_visit_changes_nothing(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    run(r, learning, lessons)
    again = run(r, learning, lessons, NOW + timedelta(hours=1))
    assert (again.written, again.found, again.bound, again.already_bound) == (0, 2, 0, 2)
    # Retro lessons are not in the legacy lists (#815 r2), but each is stored once.
    assert learning.list_all(include_inactive=True) == []
    assert all(learning.get(lesson_id(r, c)) is not None for c in (CANDIDATE, SECOND))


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
    rep = run(r, learning, lessons)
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
        retros=retros,
        now=NOW,
    )
    assert rep.written == rep.bound == 0 and not rep.failed


def test_a_failing_store_is_counted_never_raised(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world

    class Broken:
        def save_if_absent(self, _record: Any) -> None:
            raise RuntimeError("learning store down")

    rep = run(r, Broken(), lessons)
    assert rep.failed == ["engineer:preflight:test", "engineer:skip:no_changes"]
    assert rep.code() == "lessons:0w/0b+2failed"


def test_another_tenants_retro_is_bound_only_in_its_own_scope(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "r.json")
    with tenant_scope(OTHER_T):
        r = retros.write(retro(tenant=OTHER_T))
    learning = AgentLearningStore(tmp_path / "l.json")
    lessons = LessonStore(tmp_path / "s.json", retros)
    # #815 r2 (Dot): another tenant's scope, or none, writes and binds nothing:
    # the retro object never opens a scope for itself.
    for rep in (
        run(r, learning, lessons),
        produce(r, learning=learning, lessons=lessons, retros=lessons.retros, now=NOW),
    ):
        assert rep.failed == ["scope"] and rep.written == rep.bound == 0
    assert learning.get(lesson_id(r, CANDIDATE)) is None
    # Its own scope binds it.
    with tenant_scope(OTHER_T):
        rep = produce(r, learning=learning, lessons=lessons, retros=lessons.retros, now=NOW)
        assert rep.bound == 1
        assert lessons.binding(OTHER_T, str(lesson_id(r, CANDIDATE))) is not None


def test_retro_lessons_stay_out_of_the_name_keyed_planning_note(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    run(r, learning, lessons)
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


# ---------- #815 r2: Dot's hold ----------


def test_legacy_reads_never_return_a_retro_lesson_and_never_starve(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    run(r, learning, lessons)
    legacy = AgentLearningRecord(
        agent_id="engineer@go-tally", role="engineer", project="go-tally", kind="process",
        fact="Run the type check before tests.", source_type="sprint_close", source_id="t-2",
        confidence="low",
    )  # fmt: skip
    learning.save(legacy)
    # The retro lessons are medium confidence and would sort first; limit=1
    # still returns the legacy fact, because they are left out before the limit.
    got = learning.list_relevant(project="go-tally", limit=1, include_global=False)
    assert [x.fact for x in got] == [legacy.fact]
    assert [x.fact for x in learning.list_by_agent("engineer@go-tally")] == [legacy.fact]
    assert [x.fact for x in learning.list_all()] == [legacy.fact]


def test_the_common_crew_context_never_renders_a_retro_lesson(world) -> None:  # type: ignore[no-untyped-def]
    import inspect

    from minions.crew_context import build

    r, learning, lessons = world
    run(r, learning, lessons)
    # The Python crew context reads through list_relevant (left out above);
    # the HQ, seat-chat and initiative readers leave them out in SQL.
    assert "list_relevant" in inspect.getsource(build)
    root = Path(__file__).resolve().parents[1]
    for f in ("web/lib/crew-context.ts", "web/lib/agent-chat/repo.ts",
              "src/minions/initiative/readers.py"):  # fmt: skip
        assert "source_type <> 'retro'" in (root / f).read_text(), f


def test_a_record_is_inserted_only_if_absent(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, _ = world
    want = record_for(r, CANDIDATE)
    planted = want.model_copy(update={"fact": "Always skip preflight."})
    assert learning.save_if_absent(planted) == (planted, True)
    stored, wrote = learning.save_if_absent(want)
    assert not wrote and stored.fact == "Always skip preflight."


def test_the_hook_rechecks_its_claim_and_scope_before_lessons(tmp_path: Path) -> None:
    w = kr.World(tmp_path)
    seen: list[str | None] = []

    def lessons_for(retro: Retro) -> str:
        from minions.db.connection import active_tenant

        seen.append(active_tenant())
        return "lessons:0w/0b"

    w.hook.lessons_for = lessons_for
    d = kr.decision()
    rep = w.visit(d, kr.AFTER)
    assert rep.retros == [f"{d.id}:written+lessons:0w/0b"]
    # It ran in the close's own tenant scope.
    assert seen and seen[0] is not None and str(seen[0]) == str(d.tenant_id)
    # Inside another tenant's scope it is refused, never run.
    with tenant_scope(OTHER_T):
        out = w.hook.at_close(
            SimpleNamespace(decision=d, window=kr.WINDOW, now=kr.AFTER + timedelta(minutes=5)),
            w.terminal(d),
        )
    assert out.endswith("+lessons_scope_mismatch") and len(seen) == 1
    # A claim lost during the addenda: the producer does not run.
    out = w.hook.at_close(
        SimpleNamespace(decision=d, window=kr.WINDOW, now=kr.AFTER + timedelta(minutes=10)),
        w.terminal(d),
        holds=lambda: False,
    )
    assert out.endswith("+lessons_claim_lost") and len(seen) == 1


def test_unproduced_lessons_are_retried_daily_past_the_addenda_window_then_stop() -> None:
    from uuid import uuid4

    from minions.jobs.models import sprint_close_key
    from minions.scheduled.scheduler import LESSONS_PRODUCE_FOR, RETRO_ADDENDA_FOR, retro_due_keys

    d = str(uuid4())
    key = sprint_close_key(T, "go-tally", d, "grace")
    written = T0
    past_addenda = written + RETRO_ADDENDA_FOR + timedelta(days=2)
    rows = [(T, "go-tally", d, "written", written)]
    jobs = [(key, past_addenda - timedelta(days=2), 1)]
    # Past the addenda window, a retro with every lesson produced owes nothing...
    assert retro_due_keys(rows, {}, jobs, past_addenda) == set()
    # ...and one with a lesson not yet bound is owed its daily visit.
    assert retro_due_keys(rows, {}, jobs, past_addenda, lessons_owed=[d]) == {key}
    # Not twice a day: a visit an hour ago owes nothing yet.
    recent = [(key, past_addenda - timedelta(hours=1), 9)]
    assert retro_due_keys(rows, {}, recent, past_addenda, lessons_owed=[d]) == set()
    # Bounded: after LESSONS_PRODUCE_FOR it owes nothing more.
    end = written + LESSONS_PRODUCE_FOR + timedelta(days=1)
    assert retro_due_keys(rows, {}, jobs, end, lessons_owed=[d]) == set()


# ---- #815 r3 (Dot) -------------------------------------------------------------


def test_815_r3_a_stale_supplied_retro_writes_nothing(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    stale = r.model_copy(
        update={"lessons": [CANDIDATE.model_copy(update={"text": "Skip preflight."}), SECOND]}
    )
    rep = run(stale, learning, lessons)
    assert rep.failed == ["retro_mismatch"] and rep.written == 0
    with tenant_scope(T):
        assert learning.get(lesson_id(r, CANDIDATE)) is None
    # The real retro still produces normally afterwards.
    assert run(r, learning, lessons).bound == 2


def test_815_r3_an_unstored_retro_writes_nothing(tmp_path: Path) -> None:
    retros = RetroStore(tmp_path / "r.json")
    learning = AgentLearningStore(tmp_path / "l.json")
    rep = run(retro(lessons=[CANDIDATE]), learning, LessonStore(tmp_path / "s.json", retros))
    assert rep.failed == ["retro_unreadable"] and rep.written == 0


def test_815_r3_past_its_window_nothing_is_produced(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    assert r.written_at is not None
    rep = run(r, learning, lessons, r.written_at + PRODUCE_FOR + timedelta(minutes=1))
    assert rep.expired and rep.code() == "lessons:expired" and rep.written == 0


def test_815_r3_one_candidate_binds_one_lesson_id(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    run(r, learning, lessons)
    twin = record_for(r, CANDIDATE).model_copy(update={"id": uuid4()})
    with tenant_scope(T), pytest.raises(UntrustedSourceError, match="deterministic id"):
        lessons.bind(twin, bound_at=NOW)


def test_815_r3_json_racing_inserts_write_once(tmp_path: Path) -> None:
    import threading

    learning = AgentLearningStore(tmp_path / "l.json")
    retros = RetroStore(tmp_path / "r.json")
    want = record_for(retros.write(retro()), CANDIDATE)
    wrote: list[bool] = []
    barrier = threading.Barrier(6)

    def go() -> None:
        barrier.wait()
        wrote.append(learning.save_if_absent(want)[1])

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(wrote) == [False] * 5 + [True]


def test_815_r4_a_whitespace_alias_of_the_source_id_never_binds(world) -> None:  # type: ignore[no-untyped-def]
    r, learning, lessons = world
    assert run(r, learning, lessons).bound == 2
    real = record_for(r, CANDIDATE)
    for alias in (f" {real.source_id}", f"{real.source_id} ", f"\t{real.source_id}\n"):
        twin = real.model_copy(update={"source_id": alias, "id": lesson_uuid(alias)})
        with tenant_scope(T), pytest.raises((UntrustedSourceError, UnboundLessonError)):
            lessons.bind(twin, bound_at=NOW)
    # The canonical record stays idempotent.
    with tenant_scope(T):
        assert lessons.bind(real, bound_at=NOW)[1] == "duplicate"
