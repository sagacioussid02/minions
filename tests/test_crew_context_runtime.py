"""crew-context task 2: every agent reads the same context."""

from __future__ import annotations

from typing import Any

import pytest

from minions.agents.roster import build_named_agent
from minions.crew_context import runtime
from minions.crew_context.build import build_context
from minions.crew_context.lines import CREW_WORDS
from minions.crew_context.model import render
from minions.crews.factory import make_crewai_agent
from minions.models.roles import Role
from minions.settings.model import TeamSettings
from tests.test_crew_context import TID, _manifest, _sources


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str | None, str]]:
    """The context switched on, built from fake stores; records each build."""
    built: list[tuple[str | None, str]] = []
    m = _manifest(TeamSettings.from_preset("lean"))

    def builder(tid: str | None, project: str) -> str:
        built.append((tid, project))
        return render(build_context(TID, m, _sources(m)))

    runtime.clear_cache()
    monkeypatch.setattr(runtime, "builder", builder)
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    yield built
    runtime.clear_cache()


def _backstory(role: Role, project: str | None, **kw: Any) -> str:
    agent = build_named_agent(role, project=project, cadence="v0_frugal")
    return str(make_crewai_agent(agent, api_key="test", **kw).backstory)


def test_any_agent_answers_the_three_questions_from_the_records(context: Any) -> None:
    """R11 acceptance: this sprint's goals, what it may merge, who to escalate design to."""
    for role in (Role.ENGINEER, Role.PRODUCT_OWNER, Role.PRINCIPAL):
        text = _backstory(role, "demo")
        assert "Sprint 3: Ship billing" in text
        assert CREW_WORDS["merge"]["crew_low"] in text
        assert "Design or technical approach: Ask the Principal Engineer" in text


def test_the_context_replaces_the_roster_and_safety_stays(context: Any) -> None:
    text = _backstory(Role.ENGINEER, "demo")
    assert "# Your team" not in text
    assert "# Project context: Demo" in text
    assert text.index("# Project context") < text.index("# Hard Rules")


def test_a_shared_seat_reads_the_runs_project(context: Any) -> None:
    with runtime.for_run("demo"):
        text = _backstory(Role.CODE_AUDITOR, None)
    assert "# Project context: Demo" in text
    assert "# Project context" not in _backstory(Role.CODE_AUDITOR, None)


def test_built_once_per_project_not_per_agent(context: Any) -> None:
    for _ in range(4):
        _backstory(Role.ENGINEER, "demo")
    assert len(context) == 1


def test_no_database_runs_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime.clear_cache()
    monkeypatch.setattr(runtime, "enabled", lambda: False)
    notes: list[str] = []

    class Run:
        id = "r1"

        def note(self, text: str, **_: Any) -> None:
            notes.append(text)

    monkeypatch.setattr("minions.runs.api.current_run", lambda: Run())
    text = _backstory(Role.ENGINEER, "demo")
    _backstory(Role.PRODUCT_OWNER, "demo")
    assert "# Project context" not in text
    assert notes == [runtime.UNAVAILABLE]


def test_a_failing_build_never_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime.clear_cache()
    monkeypatch.setattr(runtime, "enabled", lambda: True)

    def boom(tid: str | None, project: str) -> str:
        raise RuntimeError("db down")

    monkeypatch.setattr(runtime, "builder", boom)
    assert runtime.context_text("demo") is None
    runtime.clear_cache()


def test_direct_calls_get_it_ahead_of_their_system_message(context: Any) -> None:
    msgs = [{"role": "system", "content": "You are the PO."}, {"role": "user", "content": "hi"}]
    out = runtime.with_context(msgs, tenant_id=TID, project="demo")
    assert out[0]["content"].startswith("# Project context: Demo")
    assert out[0]["content"].endswith("You are the PO.")
    assert out[1] == msgs[1] and msgs[0]["content"] == "You are the PO."
