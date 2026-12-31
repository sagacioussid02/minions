"""ten-sprint-plan task 3: the owner's intent and the accepted dossier in the
direction meeting, the two Product Owner rules, and the grounding check on
assumptions about money and personal use."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from minions.direction.model import Assumption
from minions.direction.session import (
    INTENT_RULE,
    MANAGER,
    NO_INTENT_RULE,
    PO,
    DirectionInputs,
    draft_direction,
    ungrounded_assumptions,
)
from minions.direction.wiring import dossier_summary, intent_for
from minions.dossiers.accepted import summary_lines
from minions.models.dossier import DossierDraft, DossierStatus
from minions.settings.model import Intent, ProjectSettings
from minions.settings.store import SettingsStore
from tests.test_direction_session import Script, _inputs, manager

TENANT = "00000000-0000-0000-0000-000000000001"
DOSSIER = [
    "Purpose: A recipe planner for one household.",
    "Functional requirements: Plan a week of meals.",
]
V2 = """---
crew: discoverer/v2
---
# Purpose
A recipe planner for one household. `owner:onboarding`

# Functional requirements

- Plan a week of meals. `src/plan.ts:1-20`
# Non-functional requirements
# Branching & working agreements
- Work merges into `main` by pull request. `github:default-branch`
# Architecture
Next.js app.
"""


class SystemScript(Script):
    """Also records each seat's system message (where the rule goes)."""

    def __init__(self, *manager_replies: str) -> None:
        super().__init__(*manager_replies)
        self.system: dict[str, str] = {}

    def __call__(self, seat: str, messages: list[dict[str, str]]) -> str:
        self.system.setdefault(seat, messages[0]["content"])
        return super().__call__(seat, messages)


def _intent(**kw: Any) -> Intent:
    return Intent.model_validate(kw)


def test_summary_lines_take_one_line_per_direction_section() -> None:
    assert summary_lines(V2) == [
        "Purpose: A recipe planner for one household. `owner:onboarding`",
        "Functional requirements: Plan a week of meals. `src/plan.ts:1-20`",
        "Branching & working agreements: Work merges into `main` by pull request. "
        "`github:default-branch`",
    ]
    assert summary_lines("# Architecture\nOld v1 dossier.\n") == []


def test_intent_and_dossier_reach_the_meeting_with_relative_sprints() -> None:
    inputs = _inputs(
        intent=_intent(
            vision="The household's one meal plan",
            targets=["Weekly use"],
            sprint_goals=[{"sprint": 4, "text": "Shopping list"}, {"sprint": 6, "text": "Pantry"}],
        ),
        dossier=DOSSIER,
    )
    ctx = inputs.context()
    assert "## The owner's intent (fixed)" in ctx
    assert "Sprint 4 (sprint 1 of this direction): Shopping list" in ctx
    assert "Sprint 6 (sprint 3 of this direction): Pantry" in ctx
    assert "- Purpose: A recipe planner for one household." in ctx


def test_with_intent_the_po_and_manager_keep_it_fixed() -> None:
    call = SystemScript(manager())
    draft_direction(_inputs(intent=_intent(vision="v")), call)
    assert INTENT_RULE in call.system[PO] and INTENT_RULE in call.system[MANAGER]
    assert NO_INTENT_RULE not in call.system[PO]


def test_without_intent_goals_come_from_the_dossier_as_assumptions() -> None:
    call = SystemScript(manager())
    draft_direction(_inputs(intent=_intent(), dossier=DOSSIER), call)
    assert NO_INTENT_RULE in call.system[PO] and NO_INTENT_RULE in call.system[MANAGER]
    assert "## The owner's intent" not in call.sent[0][1]


def _with_assumptions(*texts: str) -> Any:
    from minions.direction.model import ProjectDirection
    from tests.test_direction_model import body

    return ProjectDirection.model_validate(body(assumptions=[{"text": t} for t in texts]))


def test_money_and_personal_use_assumptions_must_name_their_source() -> None:
    d = _with_assumptions(
        "A personal project for one household (Purpose)",
        "Could earn money from a subscription, see pricing.md",
        "No revenue model yet",
        "Users plan on Sundays",
    )
    assert ungrounded_assumptions(d, _inputs(dossier=DOSSIER)) == ["No revenue model yet"]
    answered = d.model_copy(
        update={"assumptions": [Assumption(text="Hobby project", from_question="q1")]}
    )
    assert ungrounded_assumptions(answered, _inputs(dossier=DOSSIER)) == []


def test_an_unsourced_judgement_gets_one_retry_then_is_dropped() -> None:
    bad = manager(assumptions=[{"text": "A hobby project"}, {"text": "Weekly users"}])
    call = SystemScript(bad, bad)
    r = draft_direction(_inputs(dossier=DOSSIER), call)
    assert r.direction is not None
    assert [a.text for a in r.direction.assumptions] == ["Weekly users"]
    assert any("unsourced assumption" in x for x in r.dropped)
    assert "do not say where they came from" in call.sent[-1][1]


def test_a_sourced_retry_is_kept() -> None:
    bad = manager(assumptions=[{"text": "A hobby project"}])
    good = manager(assumptions=[{"text": "A hobby project (Purpose)"}])
    r = draft_direction(_inputs(dossier=DOSSIER), SystemScript(bad, good))
    assert r.direction is not None and r.dropped == []
    assert [a.text for a in r.direction.assumptions] == ["A hobby project (Purpose)"]


class _Dossiers:
    def __init__(self, drafts: list[DossierDraft]) -> None:
        self.drafts = drafts

    def list_for_project(
        self, project: str, status: DossierStatus | None = None, limit: int = 100
    ) -> list[DossierDraft]:
        return self.drafts


def test_wiring_reads_the_saved_intent_and_the_accepted_dossier(tmp_path) -> None:  # type: ignore[no-untyped-def]
    settings = SettingsStore(tmp_path / "s.json")
    assert intent_for(settings, TENANT, "p") is None
    settings.save(TENANT, "p", ProjectSettings(), by="owner", expected_version=0)
    assert intent_for(settings, TENANT, "p") is None  # saved but empty
    settings.save(
        TENANT, "p", ProjectSettings(intent=_intent(vision="v")), by="owner", expected_version=1
    )
    found = intent_for(settings, TENANT, "p")
    assert found is not None and found.vision == "v"

    draft = DossierDraft(
        project="p",
        commit_sha="a" * 40,
        generated_at=datetime(2026, 12, 1, tzinfo=UTC),
        status=DossierStatus.MERGED,
        markdown=V2,
        crew_version="discoverer/v2",
    )
    assert dossier_summary(_Dossiers([draft]), "p")[0].startswith("Purpose:")
    assert dossier_summary(_Dossiers([]), "p") == []


def test_inputs_default_to_no_intent_and_no_dossier() -> None:
    i = DirectionInputs(project="p", starts_at_sprint=0, profile=None)
    assert not i.has_intent and i.dossier == []
