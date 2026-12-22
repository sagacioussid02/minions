"""The progress summary and the direction meeting are runs (run-records task 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minions.direction.session import run_direction_draft
from minions.direction.store import DirectionStore
from minions.progress.run import run_progress_summary
from minions.progress.store import SummaryStore
from minions.runs.store import RunStore
from tests.test_direction_session import Script, _inputs, manager
from tests.test_progress_summary import T, _run

TID = "11111111-1111-1111-1111-111111111111"


def test_the_summary_is_a_run_only_when_it_writes(tmp_path: Path) -> None:
    runs = RunStore(tmp_path / "runs.json")
    kw: dict[str, Any] = {
        "tenant_id": TID, "project": "p", "store": SummaryStore(tmp_path / "s.json"),
        "gh": None, "now": T, "call": lambda _m: "{}", "run_store": runs,
    }  # fmt: skip
    run_progress_summary(runs=[_run(1, T)], dry_run=True, **kw)
    assert runs._runs() == []
    out = run_progress_summary(runs=[_run(1, T)], dry_run=False, **kw)
    (run,) = runs._runs()
    assert run.kind == "summary" and run.state == "succeeded"
    assert any(e.detail.get("text") == out for e in runs.events(TID, run.id))


def _draft(tmp_path: Path, call: Any) -> tuple[str, RunStore]:
    runs = RunStore(tmp_path / "runs.json")
    out = run_direction_draft(
        tenant_id=TID, inputs=_inputs(), call=call, directions=DirectionStore(tmp_path / "d.json"),
        save_question=lambda _q: None, record_turns=None, now=T, dry_run=False, run_store=runs,
    )  # fmt: skip
    return out, runs


def test_the_direction_meeting_is_a_run(tmp_path: Path) -> None:
    out, runs = _draft(tmp_path, Script(manager()))
    (run,) = runs._runs()
    assert out.startswith("drafted") and run.kind == "direction" and run.state == "succeeded"


def test_a_meeting_with_no_draft_fails_its_run_as_work(tmp_path: Path) -> None:
    bad = "not json"
    out, runs = _draft(tmp_path, Script(bad, bad))
    (run,) = runs._runs()
    assert out.startswith("no draft")
    assert run.failure is not None and run.failure.kind == "work"
