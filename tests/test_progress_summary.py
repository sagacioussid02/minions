"""project-direction A2: "what changed" rests on the diff, never on what a PR
says about itself."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.progress.model import SummaryPoint
from minions.progress.paths import classify_path
from minions.progress.run import read_pr, run_progress_summary
from minions.progress.store import SummaryStore
from minions.progress.writer import (
    ChangedFile,
    MergedPR,
    check_points,
    fallback_points,
    point_reasons,
    prompt,
    write_points,
)
from minions.scheduled.worker import JobFailedError, make_progress_summary_handler

T = datetime(2026, 12, 10, 12, tzinfo=UTC)
H = timedelta(hours=1)


def _pr(n: int, title: str, *paths: str, at: datetime = T) -> MergedPR:
    return MergedPR(
        number=n, title=title, merged_at=at, files=[ChangedFile(p, 10, 1) for p in paths]
    )


CODE = _pr(12, "Add currency formatting", "src/money.ts", "src/money.test.ts", at=T)
TESTS = _pr(13, "Cover rounding edge cases", "src/round.test.ts", at=T - H)
BODY_LIES = _pr(14, "Tidy imports", "src/index.ts", at=T - 2 * H)  # its body said "CI green"
PRS = {p.number: p for p in (CODE, TESTS, BODY_LIES)}


def _point(text: str, prs: list[int], area: str) -> SummaryPoint:
    return SummaryPoint(text=text, prs=prs, area=area)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("path", "cls"),
    [
        ("src/money.ts", "code"),
        ("src/money.test.ts", "tests"),
        ("tally_test.go", "tests"),
        (".github/workflows/ci.yml", "ci"),
        ("README.md", "docs"),
        ("docs/guide.html", "docs"),
        ("package.json", "deps"),
        ("pnpm-lock.yaml", "deps"),
        ("requirements-dev.txt", "deps"),
        (".eslintrc", "config"),
    ],
)
def test_paths_are_classified(path: str, cls: str) -> None:
    assert classify_path(path) == cls


def test_a_ci_point_needs_a_workflow_file_in_the_cited_prs() -> None:
    p = _point("CI now runs the test suite on every PR", [14], "ci")
    assert "the cited PRs changed no such files" in " ".join(point_reasons(p, PRS))


def test_status_and_outcome_claims_are_dropped() -> None:
    for text in ("All tests now pass", "CI is green again", "Formatting is 40% faster"):
        assert point_reasons(_point(text, [12], "behaviour"), PRS), text


def test_citations_must_be_merged_crew_prs() -> None:
    assert point_reasons(_point("Formats money", [99], "behaviour"), PRS)
    assert point_reasons(_point("Formats money", [], "behaviour"), PRS)


def test_a_named_path_must_be_in_the_cited_diff() -> None:
    ok = _point("Money formatting lives in src/money.ts", [12], "behaviour")
    bad = _point("Rewrote src/billing/invoice.ts", [12], "behaviour")
    assert point_reasons(ok, PRS) == []
    assert point_reasons(bad, PRS)


def test_backed_points_survive_and_the_list_is_capped() -> None:
    many = [_point(f"Money formats consistently ({i})", [12], "behaviour") for i in range(8)]
    assert len(check_points(many, PRS)) == 5


def test_the_fallback_labels_from_the_diff_not_the_title() -> None:
    functional, non = fallback_points(list(PRS.values()))
    assert [p.prs for p in functional] == [[12], [14]]
    assert functional[0].text.startswith("Code and tests changed: Add currency formatting")
    (tests_point,) = non
    assert tests_point.area == "tests"
    assert tests_point.text == "Tests changed: Cover rounding edge cases (#13)"


def test_the_writer_never_sees_a_pr_body() -> None:
    class GH:
        def get_pull_request(self, number: int) -> Any:
            return SimpleNamespace(title="Tidy imports", body="All checks pass, CI green")

        def list_pull_request_files(
            self, number: int, *, per_page: int = 30
        ) -> list[dict[str, Any]]:
            return [{"filename": "src/index.ts", "additions": 3, "deletions": 3}]

    run = EngineerRunRecord(
        decision_id="d", project="p", completed_at=T, pr_number=14, pr_state="merged", merged_at=T
    )
    pr = read_pr(run, GH())
    assert not hasattr(pr, "body")
    text = prompt([pr])
    assert "green" not in text and "pass" not in text


def test_a_model_point_that_fails_is_replaced_by_the_fallback() -> None:
    def model(_messages: list[dict[str, str]]) -> str:
        return (
            '{"functional": [{"text": "Money now formats with currency symbols", "prs": [12], '
            '"area": "behaviour"}], "non_functional": [{"text": "CI is green", "prs": [14], '
            '"area": "ci"}]}'
        )

    functional, non, writer = write_points(list(PRS.values()), model)
    assert [p.text for p in functional] == ["Money now formats with currency symbols"]
    assert [p.prs for p in non] == [[13]]  # the CI claim was dropped, the fallback filled in
    assert writer == "model"


def test_a_failed_call_falls_back() -> None:
    def down(_messages: list[dict[str, str]]) -> str:
        raise RuntimeError("provider down")

    _, _, writer = write_points(list(PRS.values()), down)
    assert writer == "fallback"


def _run(n: int, at: datetime, state: str = "merged") -> EngineerRunRecord:
    return EngineerRunRecord(
        decision_id=f"d{n}", project="p", completed_at=at, pr_number=n, pr_state=state,
        merged_at=at if state == "merged" else None, files_changed=["src/a.ts"],
    )  # fmt: skip


def test_the_pass_writes_once_per_new_merge(tmp_path: Path) -> None:
    store = SummaryStore(tmp_path / "s.json")
    called: list[int] = []

    def model(_m: list[dict[str, str]]) -> str:
        called.append(1)
        return "{}"

    kw: dict[str, Any] = {"tenant_id": "t", "project": "p", "store": store, "gh": None, "now": T}
    assert run_progress_summary(runs=[_run(1, T, "open")], call=model, **kw) == "nothing merged yet"
    out = run_progress_summary(runs=[_run(1, T)], call=model, dry_run=True, **kw)
    assert out.startswith("would write") and store.get("t", "p") is None and not called
    assert run_progress_summary(runs=[_run(1, T)], call=model, dry_run=False, **kw).startswith(
        "wrote"
    )
    assert run_progress_summary(runs=[_run(1, T)], call=model, dry_run=False, **kw) == "up to date"
    s = store.get("t", "p")
    assert s is not None and s.through_merged_at == T and s.writer == "fallback"


def test_the_handler_needs_a_project() -> None:
    handle = make_progress_summary_handler(run=lambda _t, _p: "ok")
    with pytest.raises(JobFailedError):
        handle(SimpleNamespace(project=None, tenant_id="t"))  # type: ignore[arg-type]
