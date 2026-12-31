"""#258: crew notes name the PRs they count."""

from __future__ import annotations

from datetime import UTC, datetime

from minions.agile.pr_refs import pr_refs, pr_state_line
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.scheduled.scrum import _summary

URL = "https://github.com/acme-labs/demo-site/pull/{}"


def _run(n: int | None, state: str | None, *, url: bool = True) -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id=f"dec-{n}-{state}",
        project="demo-site",
        completed_at=datetime(2026, 12, 9, tzinfo=UTC),
        pr_url=URL.format(n) if url and n is not None else None,
        pr_number=None,  # stub records carry only the URL
        pr_state=state,
    )


def test_scrum_summary_names_the_open_and_the_merged_pr() -> None:
    # The #255 situation: #2 merged, #3 deliberately held open.
    runs = [_run(3, "open"), _run(2, "merged")]
    summary = _summary("demo-site", [], runs, [], [], ["next"], waiting_on_operator=0)
    assert "PRs open: #3; merged: #2" in summary
    assert "PR(s)" not in summary


def test_unsynced_pr_counts_as_open_and_runs_without_a_pr_are_ignored() -> None:
    runs = [_run(5, None), _run(None, None, url=False)]
    assert pr_state_line(runs) == "PRs open: #5; merged: none"


def test_closed_prs_are_neither_open_nor_merged() -> None:
    assert pr_state_line([_run(7, "closed")]) == "PRs open: none; merged: none"


def test_refs_dedupe_and_cap() -> None:
    runs = [_run(1, "open"), _run(1, "open")] + [_run(n, "open") for n in range(2, 10)]
    assert pr_refs(runs) == "#1, #2, #3, #4, #5, #6 and 3 more"
