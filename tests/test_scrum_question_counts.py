"""Scrum question counts carry their slice labels (#393).

The PO persona once cited scrum's bare live total ("18 open questions") to
an operator whose inbox was empty. Scrum now writes both slices, labelled —
waiting on the operator vs live across the crew — in the summary prose and
as structured fields on the activity payload.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.agile.store import AgileStore
from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.store import QuestionStore
from minions.scheduled.scrum import run_scrum


def _manifest(projects_dir: Path, name: str, src: Path) -> None:
    src.mkdir()
    (src / "README.md").write_text(f"# {name}")
    (projects_dir / f"{name}.yaml").write_text(
        f"name: {name}\ndescription: fixture\nsource:\n  kind: local\n  path: {src}\n"
        "  default_branch: main\nweekly_budget_usd: 1.0\nmonthly_budget_usd: 4.0\n"
        "owner: t@t\n"
    )


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.projects = tmp_path / "projects"
        self.projects.mkdir()
        _manifest(self.projects, "demo-site", tmp_path / "demo-site")
        self.decisions = DecisionStore(tmp_path / "d.json")
        self.runs = EngineerRunStore(tmp_path / "r.json")
        self.agile = AgileStore(tmp_path / "a.json")
        self.questions = QuestionStore(tmp_path / "q.json")
        self.activity = tmp_path / "activity.jsonl"

    def ask(self, target: str, status: QuestionStatus, text: str, **kw: object) -> QuestionRecord:
        q = QuestionRecord(
            project="demo-site", asker_role="engineer", asker_agent_id="eng@demo-site",
            target_role=target, question=text, status=status, **kw,  # type: ignore[arg-type]
        )  # fmt: skip
        self.questions.save(q)
        return q

    def scrum(self, now: datetime) -> None:
        run_scrum(
            projects_dir=self.projects, store=self.decisions, engineer_runs_store=self.runs,
            agile_store=self.agile, questions_store=self.questions,
            activity_log_path=self.activity, now=now,
        )  # fmt: skip

    def summary(self) -> str:
        rituals = [r for r in self.agile.list_rituals("demo-site") if r.ritual == "scrum"]
        rituals.sort(key=lambda r: r.period_end)
        return rituals[-1].summary

    def payload(self) -> dict:
        rows = [json.loads(line) for line in self.activity.read_text().splitlines()]
        return [r for r in rows if r["event"] == "scrum_created"][-1]


def _now() -> datetime:
    return datetime.now(UTC)


def test_live_total_is_never_presented_as_waiting_on_the_operator(tmp_path: Path) -> None:
    """The #393 fixture: 18 live across the crew, 0 waiting on the operator."""
    w = World(tmp_path)
    targets = ["manager", "product_owner", "engineer", "cto"]
    statuses = [QuestionStatus.OPEN, QuestionStatus.ASKED, QuestionStatus.ESCALATED]
    for i in range(18):
        w.ask(targets[i % len(targets)], statuses[i % len(statuses)], f"Crew question {i}?")

    w.scrum(_now())

    summary = w.summary()
    assert "0 question(s) waiting on the operator" in summary
    assert "18 live across the crew" in summary
    assert "18 open question(s)" not in summary  # the old unlabelled format
    payload = w.payload()
    assert payload["questions_waiting_count"] == 0
    assert payload["questions_live_count"] == 18


def test_an_answer_drops_the_waiting_count_while_the_question_stays_live(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    waiting = w.ask("operator", QuestionStatus.ASKED, "Which flow ships first?")
    w.ask("manager", QuestionStatus.OPEN, "Who reviews the schema change?")
    w.ask("product_owner", QuestionStatus.OPEN, "Is the beta scope frozen?")

    now = _now()
    w.scrum(now)
    assert "1 question(s) waiting on the operator" in w.summary()
    assert "3 live across the crew" in w.summary()
    assert w.payload()["questions_waiting_count"] == 1

    # The operator answers; the record keeps its live status until the
    # crew-side lifecycle closes it. The waiting slice must already say 0.
    answered = w.questions.get(waiting.id)
    answered.answer = "The onboarding flow."
    answered.answered_by = "operator"
    w.questions.save(answered)

    w.scrum(now + timedelta(hours=48))
    summary = w.summary()
    assert "0 question(s) waiting on the operator" in summary
    assert "3 live across the crew" in summary
    payload = w.payload()
    assert payload["questions_waiting_count"] == 0
    assert payload["questions_live_count"] == 3


def test_an_answered_status_question_leaves_both_slices(tmp_path: Path) -> None:
    w = World(tmp_path)
    q = w.ask("operator", QuestionStatus.ASKED, "Ship it?")
    now = _now()
    w.scrum(now)
    assert w.payload()["questions_waiting_count"] == 1

    done = w.questions.get(q.id)
    done.answer = "Yes."
    done.answered_by = "operator"
    done.status = QuestionStatus.ANSWERED
    w.questions.save(done)

    w.scrum(now + timedelta(hours=48))
    payload = w.payload()
    assert payload["questions_waiting_count"] == 0
    assert payload["questions_live_count"] == 0
