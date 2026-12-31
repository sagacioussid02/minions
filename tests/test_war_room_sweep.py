"""War Room mode, chunk 3: cadence and escalation (openspec war-room-mode D4; #178)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from minions.jobs.models import JobKind, war_room_replan_key
from minions.models.question import QuestionRecord, QuestionStatus
from minions.war_room.models import WarRoom
from minions.war_room.store import WarRoomStore
from minions.war_room.sweep import (
    RoomInput,
    TaskView,
    classify_question,
    latest_digest_slot,
    run_war_room_sweep,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TENANT = "00000000-0000-4000-8000-0000000000aa"
DECLARED = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)  # a Monday, 09:00 UTC
PR = "https://github.com/acme-labs/demo-site/pull/7"


class Harness:
    def __init__(self, tmp_path: Path, *, hours: int = 48) -> None:
        self.store = WarRoomStore(tmp_path / "war_rooms.json")
        self.room = self.store.declare(
            WarRoom(
                tenant_id=TENANT,
                project="demo-site",
                outcome="Checkout works on mobile Safari",
                ends_at=DECLARED + timedelta(hours=hours),
                declared_by="owner",
                created_at=DECLARED,
            )
        )
        self.sent: list[tuple[str, str, str]] = []
        self.replans: list[tuple[str, str]] = []
        self.saved: list[QuestionRecord] = []
        self.fail_send = False

    def send(self, tenant: str, subject: str, body: str) -> None:
        if self.fail_send:
            raise RuntimeError("smtp down")
        self.sent.append((tenant, subject, body))

    def enqueue(self, room: WarRoom, job_project: str, reason: str) -> None:
        self.replans.append((job_project, reason))

    def input(self, **kw: Any) -> RoomInput:
        room = next(r for r in self.store.active_all() if r.id == self.room.id)
        kw.setdefault("job_project", "demo-site")
        return RoomInput(room=room, **kw)

    def sweep(self, now: datetime, *inputs: RoomInput) -> Any:
        return run_war_room_sweep(
            list(inputs),
            now=now,
            store=self.store,
            save_question=self.saved.append,
            send=self.send,
            enqueue_replan=self.enqueue,
        )


def _question(**kw: Any) -> QuestionRecord:
    base: dict[str, Any] = {
        "project": "demo-site",
        "asker_role": "scrum",
        "asker_agent_id": "scrum@demo-site",
        "target_role": "product_owner",
        "question": "CI keeps failing on the Safari job: retry or narrow it?",
        "created_at": DECLARED + timedelta(hours=1),
    }
    return QuestionRecord(**(base | kw))


P0_TASK = TaskView("Fix checkout button", "p0", "review", PR)


# ---- pure helpers ------------------------------------------------------------


def test_digest_slots_are_08_and_16_in_the_project_timezone() -> None:
    at = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    assert latest_digest_slot(at, "UTC") == datetime(2026, 12, 14, 8, 0, tzinfo=UTC)
    assert latest_digest_slot(datetime(2026, 12, 14, 7, 0, tzinfo=UTC), None) == datetime(
        2026, 12, 13, 16, 0, tzinfo=UTC
    )
    # 12:00 UTC is 17:30 in Kolkata: the 16:00 IST slot (10:30 UTC).
    assert latest_digest_slot(at, "Asia/Kolkata") == datetime(2026, 12, 14, 10, 30, tzinfo=UTC)
    # An unknown zone falls back to UTC rather than failing the sweep.
    assert latest_digest_slot(at, "Mars/Olympus") == datetime(2026, 12, 14, 8, 0, tzinfo=UTC)


def test_a_question_blocking_p0_or_p1_work_is_a_p1_blocker(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    did = str(uuid4())
    inp = h.input(tasks=[P0_TASK], urgent_decision_ids={did})
    assert classify_question(_question(related_pr_url=PR), inp) == "p1"
    assert classify_question(_question(related_decision_id=did), inp) == "p1"
    assert classify_question(_question(related_pr_url="https://x/pull/9"), inp) == "p2"
    p2_task = TaskView("Dark mode", "p2", "review", "https://x/pull/9")
    assert (
        classify_question(_question(related_pr_url=p2_task.pr_url), h.input(tasks=[p2_task]))
        == "p2"
    )


# ---- expiry ------------------------------------------------------------------


def test_an_expired_room_ends_at_its_time_box_and_the_owner_hears_once(tmp_path: Path) -> None:
    h = Harness(tmp_path, hours=24)
    now = DECLARED + timedelta(hours=25)
    inp = h.input(tasks=[TaskView("Fix checkout button", "p0", "done", PR, now)])
    report = h.sweep(now, inp)

    assert report.ended == ["demo-site"]
    ended = h.store.recent(TENANT)[0]
    assert ended.status == "ended"
    assert ended.end_reason == "time box ran out"
    assert ended.ended_at == DECLARED + timedelta(hours=24)
    assert h.store.active_all() == []
    [(tenant, subject, body)] = h.sent
    assert tenant == TENANT
    assert subject.startswith("[minions/demo-site] War room ended:")
    assert "P0 shipped: 1 of 1" in body
    assert "P2 work carries on" in body
    assert h.replans == []

    # The same stale input again (an overlapping pass): nothing more.
    assert h.sweep(now, inp).ended == []
    assert len(h.sent) == 1


# ---- blockers ------------------------------------------------------------------


def test_a_blocker_is_labelled_escalated_and_triggers_a_replan(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    blocker = _question(related_pr_url=PR)
    other = _question(question="Which font for the docs?", related_pr_url="https://x/pull/9")
    before = _question(created_at=DECLARED - timedelta(hours=1), related_pr_url=PR)
    now = DECLARED + timedelta(hours=2)  # 11:00: no digest slot since declaring

    report = h.sweep(now, h.input(tasks=[P0_TASK], questions=[blocker, other, before]))

    assert blocker.war_room_priority == "p1"
    assert blocker.status is QuestionStatus.ESCALATED
    assert blocker.escalation_reason == "war room blocker (P1)"
    assert blocker.war_room_escalated_at == now
    assert other.war_room_priority == "p2"
    assert other.status is QuestionStatus.OPEN
    assert before.war_room_priority is None  # asked before the war room
    assert {q.question for q in h.saved} == {blocker.question, other.question}
    assert report.labelled == 2

    [(_, subject, body)] = h.sent
    assert subject.startswith("[minions/demo-site] War room blocker:")
    assert "What you need to do: answer it in HQ → Decisions → Questions" in body
    assert PR in body
    assert h.replans == [("demo-site", "a blocker question was raised")]

    # Next pass: already labelled, nothing repeats.
    h.sent.clear()
    h.saved.clear()
    again = h.sweep(
        now + timedelta(minutes=5), h.input(tasks=[P0_TASK], questions=[blocker, other])
    )
    assert again.labelled == 0 and h.sent == [] and h.saved == []


def test_an_owner_question_already_asked_keeps_its_status(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    asked = _question(related_pr_url=PR, status=QuestionStatus.ASKED, target_role="operator")
    h.sweep(DECLARED + timedelta(hours=2), h.input(tasks=[P0_TASK], questions=[asked]))
    assert asked.status is QuestionStatus.ASKED
    assert asked.war_room_priority == "p1"
    assert len(h.sent) == 1  # still told at once that it blocks the war room


# ---- re-plan -----------------------------------------------------------------


def test_replan_on_a_p0_merge_at_most_hourly(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    t1 = DECLARED + timedelta(minutes=30)
    merged = TaskView("Fix checkout button", "p0", "done", PR, t1)
    h.sweep(t1 + timedelta(minutes=1), h.input(tasks=[merged]))
    assert h.replans == [("demo-site", "1 P0/P1 item(s) merged")]
    assert h.store.active_all()[0].last_replan_at == t1 + timedelta(minutes=1)

    # A second merge 10 minutes later waits for the hour...
    t2 = t1 + timedelta(minutes=10)
    second = TaskView("Fix payment focus", "p1", "done", None, t2)
    h.sweep(t2 + timedelta(minutes=1), h.input(tasks=[merged, second]))
    assert len(h.replans) == 1
    # ...and goes out once the hour is up.
    h.sweep(t1 + timedelta(minutes=62), h.input(tasks=[merged, second]))
    assert len(h.replans) == 2
    # No new merge since: nothing more.
    h.sweep(t1 + timedelta(hours=3), h.input(tasks=[merged, second]))
    assert len(h.replans) == 2


def test_p2_merges_and_founder_projects_do_not_replan(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    t = DECLARED + timedelta(minutes=30)
    h.sweep(t, h.input(tasks=[TaskView("Dark mode", "p2", "done", None, t)]))
    assert h.replans == []
    founder = h.input(tasks=[TaskView("Fix checkout", "p0", "done", PR, t)], job_project=None)
    h.sweep(t + timedelta(minutes=1), founder)
    assert h.replans == []


# ---- digest ------------------------------------------------------------------


def test_digest_at_16_lists_shipped_blocked_and_needs_you(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    blocker = _question(related_pr_url=PR, war_room_priority="p1", war_room_id=str(h.room.id))
    tasks = [
        TaskView("Fix checkout button", "p0", "done", PR, DECLARED + timedelta(hours=3)),
        TaskView("Payment focus", "p1", "blocked", "https://x/pull/8"),
        TaskView("Safari CSS", "p0", "queued"),
        TaskView("Dark mode", "p2", "done", None, DECLARED + timedelta(hours=3)),
    ]
    inp = h.input(
        tasks=tasks, questions=[blocker], pending_proposals=["Sprint 4 proposal for demo-site"]
    )

    # 12:00: the last slot (08:00) is before the room existed — no digest.
    h.sweep(DECLARED + timedelta(hours=3), inp)
    assert h.sent == []

    now = datetime(2026, 12, 14, 16, 5, tzinfo=UTC)
    report = h.sweep(
        now,
        h.input(
            tasks=tasks, questions=[blocker], pending_proposals=["Sprint 4 proposal for demo-site"]
        ),
    )
    assert report.digests == ["demo-site"]
    [(_, subject, body)] = h.sent
    assert subject == "[minions/demo-site] War room digest: Checkout works on mobile Safari"
    assert "Shipped since the last digest (1):\n- P0 Fix checkout button (" + PR + ")" in body
    assert "Dark mode" not in body  # P2 isn't the war room's news
    assert "Blocked (2):\n- P1 Payment focus" in body
    assert "- question: " + blocker.question in body
    assert "- approve: Sprint 4 proposal for demo-site" in body
    assert "- answer: " + blocker.question in body
    assert "Still open: 2 P0/P1 item(s)" in body
    assert "40h 55m left" in body

    # Same slot later: no second digest.
    h.sweep(now + timedelta(minutes=30), h.input(tasks=tasks))
    assert len(h.sent) == 1
    # Next morning's 08:00 slot: shipped resets to what's new.
    h.sweep(datetime(2026, 12, 15, 8, 1, tzinfo=UTC), h.input(tasks=tasks))
    assert len(h.sent) == 2
    assert "Shipped since the last digest (0):\n- nothing merged yet" in h.sent[1][2]


def test_a_failed_digest_is_retried_on_the_next_pass(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    h.fail_send = True
    now = datetime(2026, 12, 14, 16, 5, tzinfo=UTC)
    report = h.sweep(now, h.input())
    assert report.digests == [] and report.errors
    assert h.store.active_all()[0].last_digest_at is None
    h.fail_send = False
    assert h.sweep(now + timedelta(minutes=5), h.input()).digests == ["demo-site"]


def test_one_broken_room_does_not_stop_the_others(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    broken = h.input()
    broken.timezone = "UTC"
    broken.tasks = None  # type: ignore[assignment]
    good = Harness(tmp_path / "other")
    report = run_war_room_sweep(
        [broken, good.input()],
        now=datetime(2026, 12, 14, 16, 5, tzinfo=UTC),
        store=good.store,
        save_question=good.saved.append,
        send=good.send,
        enqueue_replan=good.enqueue,
    )
    assert len(report.errors) == 1
    assert report.digests == ["demo-site"]


# ---- the store, the job kind, the wiring -------------------------------------


def test_json_store_marks_and_ends_one_room(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    at = DECLARED + timedelta(hours=1)
    h.store.mark(h.room.id, last_digest_at=at)
    h.store.mark(h.room.id, last_replan_at=at)
    room = h.store.active_all()[0]
    assert (room.last_digest_at, room.last_replan_at) == (at, at)
    assert h.store.end_room(h.room.id, "time box ran out", at) is not None
    assert h.store.end_room(h.room.id, "time box ran out", at) is None
    assert h.store.live(TENANT, at) is None


def test_replan_jobs_have_their_own_kind_and_an_hourly_key() -> None:
    assert JobKind("war_room_replan") is JobKind.WAR_ROOM_REPLAN
    at = datetime(2026, 12, 14, 10, 59, tzinfo=UTC)
    assert war_room_replan_key(TENANT, "demo-site", at) == (
        f"{TENANT}:demo-site:war_room_replan:2026121410"
    )
    assert war_room_replan_key(TENANT, "demo-site", at + timedelta(minutes=2)).endswith("11")


def test_migration_and_worker_wiring() -> None:
    sql = (REPO_ROOT / "src/minions/db/migrations/0039_war_room_cadence.sql").read_text()
    assert "ADD COLUMN IF NOT EXISTS last_digest_at" in sql
    assert "ADD COLUMN IF NOT EXISTS last_replan_at" in sql
    assert "'po_judgment', 'war_room_replan'" in sql
    main = (REPO_ROOT / "src/minions/__main__.py").read_text()
    handler = main[main.index("JobKind.WAR_ROOM_REPLAN: make_planning_handler(") :][:300]
    assert "in_flight=None" in handler
    assert "pending_proposal=pending_sprint_proposal" in handler
    assert "_run_war_room_sweep()" in main
    assert '@cron_app.command("war-room")' in main


def test_a_replan_job_plans_even_while_the_sprint_is_in_flight() -> None:
    from minions.jobs.models import Job
    from minions.scheduled.worker import make_planning_handler

    calls: list[list[str]] = []

    class Outcome:
        status, decision_id, error = "submitted", "d1", None

    handler = make_planning_handler(
        run_planning=lambda keys, job_id: (
            calls.append(keys),
            type("R", (), {"outcomes": [Outcome()]})(),
        )[1],
        pending_proposal=lambda t, p: None,
        already_planned=lambda job_id: False,
        in_flight=None,
    )
    job = Job(tenant_id=TENANT, project="demo-site", kind=JobKind.WAR_ROOM_REPLAN, run_at=DECLARED)
    assert handler(job) == "submitted proposal d1"
    assert calls == [[f"{TENANT}:demo-site"]]

    pending = make_planning_handler(
        run_planning=lambda keys, job_id: pytest.fail("must not plan over a pending proposal"),
        pending_proposal=lambda t, p: 4,
        already_planned=lambda job_id: False,
        in_flight=None,
    )
    assert pending(job) == "skipped: proposal pending (Sprint 4)"
