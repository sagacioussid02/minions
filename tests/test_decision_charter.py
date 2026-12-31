"""Regression tests for issue #224.

The scrum crew can emit a Decision whose ``type`` is ``charter`` (a
project-charter output from the ritual). Before the fix, persisting that
decision raised::

    1 validation error for Decision
    type - Input should be 'feature','bug',... or 'other'
    [input_value='charter']

so the scrum job retried 3 times and went dead. ``charter`` is now a
first-class ``DecisionType`` and round-trips through the store.
"""

from minions.approval.store import DecisionStore
from minions.models.decision import Decision, DecisionType


def _charter_payload() -> dict:
    return {
        "project": "Demo",
        "type": "charter",
        "summary": "Adopt the project charter produced by scrum",
        "rationale": "scrum ritual output",
        "risk": "low",
        "proposer_role": "product_owner",
        "proposer_agent_id": "product_owner@Demo",
    }


def test_charter_type_is_a_decision_type():
    assert DecisionType.CHARTER.value == "charter"


def test_crew_emitted_charter_payload_validates():
    # This is the exact shape that killed the scrum job: a plain dict, as
    # produced by the crew, validated at the persistence boundary.
    decision = Decision.model_validate(_charter_payload())
    assert decision.type is DecisionType.CHARTER


def test_charter_decision_round_trips_through_store(tmp_path):
    store = DecisionStore(tmp_path / "decisions.json")
    decision = Decision.model_validate(_charter_payload())
    store.save(decision)
    fetched = store.get(decision.id)
    assert fetched is not None
    assert fetched.id == decision.id
    assert fetched.type is DecisionType.CHARTER
