"""Architecture suggestions (leadership-kpis task 6)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.store import QuestionStore
from minions.suggestions.model import Suggestion, is_accepted, missing_files, parse_reply
from minions.suggestions.run import accepted_note, mode_on, open_suggestion, run_pass
from minions.suggestions.store import PassStore

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
T = "11111111-1111-1111-1111-111111111111"
PATHS = {"src/app.py", "src/db.py", "tests/test_app.py"}
GOOD = json.dumps({"problem": "db access is spread over 12 files", "proposal": "one repository module",
                   "why": "three bugs this month came from it", "files": ["src/db.py", "src/app.py"]})  # fmt: skip


def _run(
    tmp: Path, reply: str, *, now: datetime = NOW, calls: list[int] | None = None
) -> tuple[str, PassStore, QuestionStore]:
    passes, qs = PassStore(tmp / "p.json"), QuestionStore(tmp / "q.json")

    def call(_m: list[dict[str, str]]) -> str:
        if calls is not None:
            calls.append(1)
        return reply

    out = run_pass(tenant_id=T, project="demo", call=call, repo_paths=PATHS, kpi_lines=["CI pass rate: 90 %"],
                   recent_paths=["src/app.py"], passes=passes, questions=qs, now=now)  # fmt: skip
    return out, passes, qs


def test_parse_reply() -> None:
    assert (
        parse_reply("null") is None and parse_reply("") is None and parse_reply("not json") is None
    )
    assert parse_reply("```json\n" + GOOD + "\n```") is not None
    assert parse_reply(json.dumps({"problem": "x"})) is None  # missing fields: not a suggestion


def test_every_named_file_must_exist() -> None:
    s = Suggestion(problem="p", proposal="q", why="w", files=["src/db.py", "src/ghost.py"])
    assert missing_files(s, PATHS) == ["src/ghost.py"]


def test_a_grounded_suggestion_is_filed_as_a_question_that_blocks_nothing(tmp_path: Path) -> None:
    out, passes, qs = _run(tmp_path, GOOD)
    assert out == "suggested"
    q = open_suggestion(qs, "demo")
    assert q is not None and q.kind == "architecture" and q.target_role == "operator"
    assert (
        q.blocks == "nothing"
        and "Not now" in (q.default_answer or "")
        and "src/db.py" in (q.context or "")
    )
    assert passes.last(T, "demo").outcome == "suggested"  # type: ignore[union-attr]


def test_an_ungrounded_suggestion_is_dropped_and_recorded(tmp_path: Path) -> None:
    bad = json.loads(GOOD) | {"files": ["src/db.py", "src/missing.py"]}
    out, passes, qs = _run(tmp_path, json.dumps(bad))
    last = passes.last(T, "demo")
    assert out == "dropped: ungrounded" and open_suggestion(qs, "demo") is None
    assert (
        last is not None and last.outcome == "dropped" and "src/missing.py" in (last.reason or "")
    )


def test_most_weeks_say_nothing_and_a_pass_runs_at_most_weekly(tmp_path: Path) -> None:
    calls: list[int] = []
    out, passes, qs = _run(tmp_path, "null", calls=calls)
    assert out == "nothing to suggest" and passes.last(T, "demo").outcome == "none"  # type: ignore[union-attr]
    again = run_pass(tenant_id=T, project="demo", call=lambda m: GOOD, repo_paths=PATHS, kpi_lines=[], recent_paths=[],
                     passes=passes, questions=qs, now=NOW + timedelta(days=6))  # fmt: skip
    assert again == "not due"
    later = run_pass(tenant_id=T, project="demo", call=lambda m: GOOD, repo_paths=PATHS, kpi_lines=[], recent_paths=[],
                     passes=passes, questions=qs, now=NOW + timedelta(days=7))  # fmt: skip
    assert later == "suggested"


def test_no_second_suggestion_while_one_is_open(tmp_path: Path) -> None:
    _, passes, qs = _run(tmp_path, GOOD)
    out = run_pass(tenant_id=T, project="demo", call=lambda m: GOOD, repo_paths=PATHS, kpi_lines=[], recent_paths=[],
                   passes=passes, questions=qs, now=NOW + timedelta(days=8))  # fmt: skip
    assert out == "one is still open"


def test_accepted_suggestions_steer_planning_for_28_days(tmp_path: Path) -> None:
    _, _, qs = _run(tmp_path, GOOD)
    q = open_suggestion(qs, "demo")
    assert q is not None
    q.status, q.answer, q.answered_at = QuestionStatus.ANSWERED, "Accept, but keep it small", NOW
    qs.save(q)
    note = accepted_note(qs, "demo", NOW + timedelta(days=3))
    assert "one repository module" in note and "src/db.py" in note
    assert accepted_note(qs, "demo", NOW + timedelta(days=29)) == ""
    assert accepted_note(qs, "other-project", NOW) == ""
    assert (
        is_accepted("accept")
        and is_accepted("Yes, do it")
        and not is_accepted("dismiss")
        and not is_accepted("no")
    )


def test_it_is_a_dry_run_unless_switched_on(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("MINIONS_PE_SUGGESTIONS", raising=False)
    assert not mode_on()
    monkeypatch.setenv("MINIONS_PE_SUGGESTIONS", "on")
    assert mode_on()


def _arch(**kw: object) -> QuestionRecord:
    from minions.questions.ask import NOTHING, ask

    return ask(project="demo", asker_role="principal_engineer", question="Architecture suggestion. x", why="w",
               default="Not now", blocks=NOTHING, kind="architecture", created_at=NOW - timedelta(hours=1), **kw)  # fmt: skip


def test_the_sweep_asks_at_once_never_nudges_and_lapses_to_not_now() -> None:
    from tests.test_question_sweep import H, _World

    q = _arch()
    q.status = QuestionStatus.OPEN
    w = _World(q)
    w.sweep(NOW)
    assert (
        w.get(q).status is QuestionStatus.ASKED
        and w.get(q).decide_at is not None
        and len(w.emails) == 1
    )
    w.sweep(NOW + 100 * H)  # past every reminder step: nothing more is sent
    assert w.get(q).status is QuestionStatus.ASKED and len(w.emails) == 1 and not w.queued
    w.sweep(NOW + 8 * 24 * H)
    assert w.get(q).status is QuestionStatus.WITHDRAWN and "not now" in (
        w.get(q).withdrawn_reason or ""
    )
    assert not w.queued
