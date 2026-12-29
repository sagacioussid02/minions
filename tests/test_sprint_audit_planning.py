"""The last sprint's audit in planning (openspec sprint-audit task 4)."""

from __future__ import annotations

from minions.crews.planning import _AUDIT_HEADER, _sprint_context_block
from minions.models.sprint_plan import StructuredSprintPlan
from minions.sprint_audit.planning import (
    audit_note,
    audit_violations,
    last_audit_for,
    stamp_audit,
)
from minions.sprint_audit.store import StoredAudit

T = "11111111-1111-1111-1111-111111111111"


def stored(
    verdict: str, text: str = "1 of 3 planned tasks shipped a meaningful change."
) -> StoredAudit:
    return StoredAudit(
        tenant_id=T, project="demo", decision_id="d", sprint_number=4, verdict=verdict,  # type: ignore[arg-type]
        reasons=[{"code": "x", "text": text, "prs": []}], prs=[], closed_by="all_tasks_ended",
    )  # fmt: skip


def plan(answer: str = "") -> StructuredSprintPlan:
    return StructuredSprintPlan(goal="Ship checkout", addresses_audit=answer)


def test_the_note_names_the_verdict_and_asks_only_after_thin_or_invalid() -> None:
    thin = audit_note(stored("thin"))
    assert thin.startswith("The Auditor judged sprint 4 thin: 1 of 3 planned tasks shipped")
    assert '"addresses_audit"' in thin
    valid = audit_note(stored("valid", "3 of 3 planned tasks shipped."))
    assert "addresses_audit" not in valid
    assert audit_note(None) == ""
    assert audit_note(None, unavailable=True) == "The last sprint's audit is unavailable."


def test_an_empty_answer_is_a_violation_only_when_one_is_needed() -> None:
    assert audit_violations(plan(), stored("invalid"))[0].startswith('"addresses_audit" is empty')
    assert audit_violations(plan("Smaller sprint, tests first."), stored("thin")) == []
    assert audit_violations(plan(), stored("valid")) == []
    assert audit_violations(plan(), None) == []


def test_an_unanswered_audit_is_stated_in_the_plan() -> None:
    p = stamp_audit(plan(), stored("thin"))
    assert p.audit_verdict == "thin"
    assert p.addresses_audit.startswith("Not addressed:")
    assert "**After the last sprint's audit (thin):** Not addressed" in p.render_markdown()
    answered = stamp_audit(plan("Two items, each with tests."), stored("thin"))
    assert answered.addresses_audit == "Two items, each with tests."
    assert stamp_audit(plan(), None).audit_verdict is None


def test_the_audit_has_its_own_heading_with_or_without_a_direction() -> None:
    only_audit = _sprint_context_block(4, direction_note=_AUDIT_HEADER + "judged thin")
    assert "## Project direction" not in only_audit
    assert "## The last sprint's audit\njudged thin" in only_audit
    both = _sprint_context_block(4, direction_note="Milestone 1" + _AUDIT_HEADER + "judged thin")
    assert "## Project direction\nMilestone 1" in both and "## The last sprint's audit" in both


class _Store:
    def __init__(self, row: StoredAudit | None, boom: bool = False) -> None:
        self.row, self.boom = row, boom

    def latest(self, tenant_id: str, project: str) -> StoredAudit | None:
        if self.boom:
            raise RuntimeError("db down")
        return self.row


def test_last_audit_for() -> None:
    row = stored("thin")
    assert last_audit_for(_Store(row), T, "demo") == (row, False)
    assert last_audit_for(_Store(None), T, "demo") == (None, False)
    assert last_audit_for(_Store(None), T, "demo", gave_up=True) == (None, True)
    assert last_audit_for(_Store(None, boom=True), T, "demo") == (None, True)
    assert last_audit_for(None, T, "demo") == (None, False)
