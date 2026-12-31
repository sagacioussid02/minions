"""project-direction C: every question says who is asking."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from minions.generated_stamp import unstamped
from minions.models.question import QuestionRecord
from minions.models.roles import ROLE_TITLES, TEAM_OF, Role, role_teams_document
from minions.questions.attribution import asker_line
from minions.questions.service import escalate_question

GENERATED = Path(__file__).resolve().parents[1] / "web/lib/generated/role-teams.json"


def _q(role: str, **kw: object) -> QuestionRecord:
    return QuestionRecord(
        project="demo",
        asker_role=role,
        asker_agent_id=f"{role}@demo",
        target_role="operator",
        question="Who is the first user?",
        **kw,  # type: ignore[arg-type]
    )


def test_every_role_has_a_title_and_a_team() -> None:
    assert set(TEAM_OF) == set(Role)
    assert set(ROLE_TITLES) == set(Role)


def test_the_web_copy_matches_the_role_registry() -> None:
    # Regenerate with:
    #   PYTHONPATH=src python -c "import json; from minions.models.roles import
    #   role_teams_document as d; print(json.dumps(d(), indent=2))" > web/lib/generated/role-teams.json
    data = json.loads(GENERATED.read_text())
    assert data["_generated"]["generator"] == "minions.models.roles.role_teams_document"
    assert unstamped(data) == role_teams_document()


def test_a_crew_member_is_named_with_role_and_team() -> None:
    assert asker_line(_q("product_owner"), "Maya") == "Maya · Product Owner, Project team asks"


def test_a_crew_member_without_a_roster_name_shows_the_role() -> None:
    assert asker_line(_q("cto")) == "CTO, Leadership asks"


def test_a_system_process_is_never_a_person() -> None:
    assert asker_line(_q("pr_review_loop"), "Maya") == "Raised by the system · PR review"
    assert asker_line(_q("some_new_sweep")) == "Raised by the system · some new sweep"


class _Store:
    def __init__(self, q: QuestionRecord) -> None:
        self.q = q

    def get(self, _id: object) -> QuestionRecord:
        return self.q

    def save(self, q: QuestionRecord) -> None:
        self.q = q


class _Notifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def notify_text(self, *, subject: str, body: str) -> None:
        self.sent.append((subject, body))


def test_the_escalation_email_says_who_asks_why_and_the_default() -> None:
    q = _q("engineer_guardrail", why="The sprint is parked.", default_answer="Drop it.")
    n = _Notifier()
    escalate_question(uuid4(), store=_Store(q), notifier=n)  # type: ignore[arg-type]
    subject, body = n.sent[0]
    assert "Raised by the system · Engineer guardrail" in subject
    assert "Why: The sprint is parked." in body
    assert "If you don't answer: Drop it." in body


def test_old_rows_without_why_or_default_still_load() -> None:
    q = QuestionRecord.model_validate(
        {"project": "p", "asker_role": "engineer", "asker_agent_id": "engineer@p",
         "target_role": "operator", "question": "?"}
    )  # fmt: skip
    assert q.why is None and q.default_answer is None
