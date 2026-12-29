"""engineer-learning task 2: guidance from the seat's reviews."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from minions.learning.reviews import (
    MAX_LINES,
    guidance_block,
    guidance_for,
    guidance_text,
)
from minions.learning.store import AgentLearningStore
from minions.models.learning import AgentLearningRecord

SEAT = "engineer@Demo#1"
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def review(
    pr: int, themes: list[str], *, role: str = "qa_engineer", seat: str = SEAT
) -> AgentLearningRecord:
    return AgentLearningRecord(
        agent_id=seat, role="engineer", project="Demo", kind="process",
        fact=f"review of PR {pr}", source_type="review",
        source_id=f"https://github.com/x/Demo/pull/{pr}#{role}#0", confidence="medium",
        themes=themes, created_at=T0 + timedelta(hours=pr),
    )  # fmt: skip


def test_a_theme_on_two_of_the_last_five_prs_becomes_a_line() -> None:
    records = [
        review(1, ["docs", "naming"]),  # outside the window of five
        review(2, ["docs"]),
        review(3, ["tests"]),
        review(3, ["tests", "error_handling"], role="ttl"),  # same PR: counted once
        review(4, ["error_handling"]),
        review(5, ["tests"]),
        review(6, []),
    ]
    lines = guidance_for(records)
    assert [(g.theme, g.prs, g.window) for g in lines] == [
        ("tests", 2, 5),
        ("error_handling", 2, 5),
    ]
    assert lines[0].text() == (
        "Add tests for the behaviour you change, including the edge cases. "
        "(raised on 2 of your last 5 reviewed PRs)"
    )
    block = guidance_block(lines)
    assert block.startswith("## From your reviews\n- Add tests")


def test_at_most_four_lines_most_frequent_first() -> None:
    every = ["tests", "error_handling", "scope", "naming", "duplication", "types"]
    records = [review(pr, every) for pr in range(1, 4)] + [review(4, ["types"])]
    lines = guidance_for(records)
    assert len(lines) == MAX_LINES
    assert lines[0].theme == "types" and lines[0].prs == 4


def test_nothing_repeated_means_no_section(tmp_path: Path) -> None:
    assert guidance_for([review(1, ["tests"]), review(2, ["docs"])]) == []
    assert guidance_block([]) == ""
    store = AgentLearningStore(tmp_path / "learning.json")
    assert guidance_text(SEAT, store) == ""
    for r in (
        review(1, ["tests"]),
        review(2, ["tests"]),
        review(3, ["tests"], seat="engineer@Demo"),
    ):
        store.save(r)
    assert "raised on 2 of your last 2" in guidance_text(SEAT, store)  # only this seat's reviews


def test_an_unreadable_store_gives_no_guidance() -> None:
    class Broken:
        def list_by_agent(self, *_a: object, **_k: object) -> list[AgentLearningRecord]:
            raise RuntimeError("down")

    assert guidance_text(SEAT, Broken()) == ""  # type: ignore[arg-type]


def test_the_cli_prints_the_seat_guidance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import minions.__main__ as cli

    path = tmp_path / "learning.json"
    store = AgentLearningStore(path)
    for pr in (1, 2):
        store.save(review(pr, ["scope"]))
    monkeypatch.setattr(cli, "AGENT_LEARNING_PATH", path)
    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    out = CliRunner().invoke(cli.app, ["engineer", "guidance", SEAT])
    assert out.exit_code == 0, out.output
    assert "2 reviewed PR(s)" in out.output
    assert "- Keep the PR to the planned task" in out.output


def test_the_engineer_prompt_carries_the_seat_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import crewai

    from minions.crews import engineer, factory
    from minions.crews.engineer import EngineerOutput
    from minions.learning import reviews
    from tests.test_engineer_crew import _client, _decision, _manifest

    seen: list[str] = []
    asked: list[str] = []

    def fake_task(**kwargs: object) -> object:
        seen.append(str(kwargs["description"]))
        return object()

    class FakeCrew:
        def __init__(self, **_k: object) -> None: ...

        def kickoff(self) -> object:
            return SimpleNamespace(pydantic=EngineerOutput(pr_title="t", pr_body="b", files=[]))

    def fake_guidance(seat: str, store: object = None) -> str:
        asked.append(seat)
        return "## From your reviews\n- Add tests for the behaviour you change."

    monkeypatch.setattr(crewai, "Task", fake_task)
    monkeypatch.setattr(crewai, "Crew", FakeCrew)
    monkeypatch.setattr(factory, "make_crewai_agent", lambda *a, **k: object())
    monkeypatch.setattr(engineer, "_gather_context_files", lambda *a: [])
    monkeypatch.setattr(reviews, "guidance_text", fake_guidance)
    import httpx

    seat = SimpleNamespace(name=SEAT)
    engineer._run_engineer_llm(
        _decision(),
        _manifest(),
        seat,
        _client(lambda _r: httpx.Response(200, json={})),
        "main",
        "k",
    )  # type: ignore[arg-type]
    assert asked == [SEAT]
    assert "## From your reviews\n- Add tests for the behaviour you change." in seen[0]
