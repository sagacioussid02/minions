"""Scrum blockers get owners and dates (openspec question-deadlines D6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.agile.store import AgileStore
from minions.approval.store import DecisionStore
from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.store import QuestionStore
from minions.scheduled.scrum import SCRUM_BLOCKER, run_scrum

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

    def failing_pr(self, number: int = 7, attempts: int = 0) -> None:
        result = EngineerResult(
            decision_id="00000000-0000-0000-0000-000000000001",
            pr_url=f"https://github.com/acme-labs/demo-site/pull/{number}",
            pr_number=number, branch_name="minions/eng/x", files_changed=["a.py"],
            owner_agent_id="engineer@demo-site",
        )  # fmt: skip
        run = self.runs.save(result, project="demo-site")
        run.ci_conclusion = "failure"
        run.followup_attempts = attempts
        self.runs.update(run)

    def scrum(self, now: datetime, **kw: object):  # noqa: ANN201
        report = run_scrum(
            projects_dir=self.projects, store=self.decisions, engineer_runs_store=self.runs,
            agile_store=self.agile, questions_store=self.questions,
            activity_log_path=self.activity, now=now, **kw,  # type: ignore[arg-type]
        )  # fmt: skip
        return next(o for o in report.outcomes if o.project == "demo-site")


def _now() -> datetime:
    return datetime.now(UTC)


def test_every_blocker_names_who_acts(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.failing_pr(attempts=1)
    w.decisions.save(Decision(
        project="demo-site", type=DecisionType.FEATURE, summary="Add guided onboarding",
        rationale="r", proposer_role="manager", proposer_agent_id="manager@demo-site",
        status=DecisionStatus.PENDING,
    ))  # fmt: skip
    now = _now()
    asked = QuestionRecord(
        project="demo-site", asker_role="product_owner", asker_agent_id="po@demo-site",
        target_role="operator", question="Which flow ships first?",
        status=QuestionStatus.ASKED, authority="po", asked_at=now - 30 * H,
        decide_at=now + 66 * H,
    )  # fmt: skip
    w.questions.save(asked)

    out = w.scrum(now)
    actions = "\n".join(out.next_actions)
    assert "PR #7 has failing CI: engineer@demo-site is on it (retry 2 of 3)" in actions
    assert 'You: approve or reject "Add guided onboarding" in HQ' in actions
    assert "The PO asked you on" in actions and "unless you answer" in actions
    assert "should answer open questions" not in actions  # the old ownerless line


def test_a_pr_blocker_in_two_scrums_becomes_a_po_question_once(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.failing_pr()
    now = _now()
    w.scrum(now - 48 * H)
    assert w.questions.list_all() == []  # first sighting: nothing raised

    out = w.scrum(now)
    (q,) = w.questions.list_all()
    assert q.status is QuestionStatus.OPEN and q.target_role == "product_owner"
    assert q.context == f"{SCRUM_BLOCKER}PR #7 has failing CI"
    assert q.related_pr_url == "https://github.com/acme-labs/demo-site/pull/7"
    assert "another round, narrow it, or close it" in q.question
    assert any(f"raised to the PO as question {str(q.id)[:8]}" in a for a in out.next_actions)

    w.scrum(now + 48 * H)
    assert len(w.questions.list_all()) == 1  # not raised twice while it's live


def test_dry_run_raises_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.failing_pr()
    now = _now()
    w.scrum(now - 48 * H)
    w.scrum(now, dry_run=True)
    assert w.questions.list_all() == []


def test_a_question_blocking_three_scrums_is_judged_now(tmp_path: Path) -> None:
    w = World(tmp_path)
    now = _now()
    q = QuestionRecord(
        project="demo-site", asker_role="product_owner", asker_agent_id="po@demo-site",
        target_role="operator", question="Which flow ships first?",
        status=QuestionStatus.ASKED, authority="po", asked_at=now - 100 * H,
        decide_at=now + 60 * H,
    )  # fmt: skip
    w.questions.save(q)
    w.scrum(now - 96 * H)
    w.scrum(now - 48 * H)
    assert w.questions.get(q.id).decide_at == now + 60 * H  # two scrums: not yet

    out = w.scrum(now)
    assert w.questions.get(q.id).decide_at == now
    assert any("Blocked three scrums running" in a for a in out.next_actions)


@pytest.mark.parametrize(
    "change",
    [
        {"authority": "owner"},  # high risk: only the owner decides
        {"asked_at": None},  # not asked yet: the sweep asks first
    ],
)
def test_three_scrums_never_shortcut_the_owner(tmp_path: Path, change: dict) -> None:
    w = World(tmp_path)
    now = _now()
    fields = dict(
        project="demo-site", asker_role="product_owner", asker_agent_id="po@demo-site",
        target_role="operator", question="Raise it?", status=QuestionStatus.ASKED,
        authority="po", asked_at=now - 100 * H, decide_at=now + 60 * H,
    )  # fmt: skip
    fields.update(change)
    q = QuestionRecord.model_validate(fields)
    w.questions.save(q)
    for t in (now - 96 * H, now - 48 * H, now):
        w.scrum(t)
    assert w.questions.get(q.id).decide_at == now + 60 * H


def test_branch_protection_stays_the_owners_action(tmp_path: Path) -> None:
    w = World(tmp_path)
    result = EngineerResult(
        decision_id="00000000-0000-0000-0000-000000000002",
        pr_url="https://github.com/acme-labs/demo-site/pull/9", pr_number=9,
        branch_name="minions/eng/y", files_changed=["b.py"],
    )  # fmt: skip
    run = w.runs.save(result, project="demo-site")
    run.review_status = "merge_blocked"
    w.runs.update(run)
    now = _now()
    w.scrum(now - 48 * H)
    out = w.scrum(now)
    assert w.questions.list_all() == []
    assert any("You: review and merge PR #9" in a for a in out.next_actions)


def test_hourly_scrums_do_not_escalate_a_fresh_blocker(tmp_path: Path) -> None:
    """Beta design rule 5: at minionsy's hourly cadence a PR blocker became a
    PO question after two scrums (about 2h) and a paid judgment after three.
    Escalation now waits for the blocker to hold the work for 48h."""
    w = World(tmp_path)
    w.failing_pr()
    now = _now()
    for hours_ago in (3, 2, 1, 0):
        w.scrum(now - hours_ago * H)
    assert w.questions.list_all() == []

    w.scrum(now + 44 * H)  # first seen at now - 3h: held 47h
    assert w.questions.list_all() == []
    w.scrum(now + 45 * H)  # held 48h
    assert len(w.questions.list_all()) == 1


def test_a_scrum_that_would_repeat_the_last_one_writes_nothing(tmp_path: Path) -> None:
    """Beta design rule 5: work over rituals. Same blockers and nothing new
    since the last scrum means no ritual row and no feed entry."""
    w = World(tmp_path)
    w.failing_pr()
    now = _now()
    first = w.scrum(now)
    assert first.status == "recorded"
    rows = len(w.agile.list_rituals("demo-site"))
    feed = w.activity.read_text().count("scrum_created")

    again = w.scrum(now + 24 * H)
    assert again.status == "unchanged"
    assert len(w.agile.list_rituals("demo-site")) == rows
    assert w.activity.read_text().count("scrum_created") == feed

    w.failing_pr(number=8)  # something new happened
    assert w.scrum(now + 48 * H).status == "recorded"
