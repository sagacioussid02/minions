"""Scrum's PR-state line states current PR state, not period activity (RCA #3 S2).

The line was fed the scrum's 2-day activity slice, so a project whose open
PRs were last touched by an engineer run >2 days ago reported
"PRs open: none" (observed live: ts-tally, 3 open PRs). The line — and the
activity payload's open_pr_count — are now built from the project's
unwindowed run set, the same basis flow control's distinct_open_pr_count
uses. Decisions and blockers stay windowed: an old run's failing CI is
period history, not a current blocker.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.agile.store import AgileStore
from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.questions.store import QuestionStore
from minions.scheduled.scrum import run_scrum

D = timedelta(days=1)
H = timedelta(hours=1)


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
        self._seq = 0

    def pr(
        self,
        number: int,
        *,
        completed_at: datetime,
        pr_state: str | None = "open",
        ci_conclusion: str | None = None,
    ) -> None:
        self._seq += 1
        result = EngineerResult(
            decision_id=f"00000000-0000-0000-0000-{self._seq:012d}",
            pr_url=f"https://github.com/acme-labs/demo-site/pull/{number}",
            pr_number=number, branch_name=f"minions/eng/{number}", files_changed=["a.py"],
        )  # fmt: skip
        run = self.runs.save(result, project="demo-site")
        run.completed_at = completed_at
        run.pr_state = pr_state
        run.ci_conclusion = ci_conclusion
        self.runs.update(run)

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

    def blockers(self) -> list[str]:
        rituals = [r for r in self.agile.list_rituals("demo-site") if r.ritual == "scrum"]
        rituals.sort(key=lambda r: r.period_end)
        return rituals[-1].blockers

    def payload(self) -> dict:
        rows = [json.loads(line) for line in self.activity.read_text().splitlines()]
        return [r for r in rows if r["event"] == "scrum_created"][-1]


def _now() -> datetime:
    return datetime.now(UTC)


def test_open_prs_older_than_the_activity_window_still_report_open(tmp_path: Path) -> None:
    """(a) The ts-tally case: open PRs whose runs completed >2 days ago."""
    w = World(tmp_path)
    now = _now()
    for n in (3, 4, 5):
        w.pr(n, completed_at=now - 4 * D, pr_state="open", ci_conclusion="failure")

    w.scrum(now)

    assert "PRs open: #3, #4, #5; merged: none" in w.summary()
    assert w.payload()["open_pr_count"] == 3
    # Blockers stay windowed: the old runs' failing CI is not a current blocker.
    assert not any("failing CI" in b for b in w.blockers())


def test_no_open_prs_still_reports_none(tmp_path: Path) -> None:
    """(b) A project with genuinely no open PRs keeps the "none" wording."""
    w = World(tmp_path)
    now = _now()
    w.pr(2, completed_at=now - 4 * D, pr_state="merged")

    w.scrum(now)

    assert "PRs open: none; merged: #2" in w.summary()
    assert w.payload()["open_pr_count"] == 0


def test_no_pr_runs_at_all_reports_none(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.scrum(_now())
    assert "PRs open: none; merged: none" in w.summary()
    assert w.payload()["open_pr_count"] == 0


def test_recently_active_project_is_unchanged(tmp_path: Path) -> None:
    """(c) Runs inside the 2-day window read exactly as before the fix."""
    w = World(tmp_path)
    now = _now()
    w.pr(7, completed_at=now - 1 * H, pr_state="open", ci_conclusion="failure")
    w.pr(2, completed_at=now - 2 * H, pr_state="merged")

    w.scrum(now)

    assert "PRs open: #7; merged: #2" in w.summary()
    assert w.payload()["open_pr_count"] == 1
    # And its in-window blocker still fires.
    assert any("PR #7 has failing CI" in b for b in w.blockers())
