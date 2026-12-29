"""#299 chunk 2: plan items that contradict the repo's facts are retried, then dropped."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minions.approval.store import DecisionStore
from minions.crews import planning
from minions.crews.plan_grounding import (
    MAX_LOOKUPS,
    drop_ungrounded,
    grounding_violations,
)
from minions.crews.planning import PlanningNothingGroundedError, run_planning_crew
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import DoneRef, IssueRef, ProjectProfile, StackFacts

REPO_ROOT = Path(__file__).resolve().parents[1]


def _profile(**over: object) -> ProjectProfile:
    """The beta repo's facts: one Python script, no CI, #1 closed by PR #4."""
    base: dict[str, object] = {
        "project": "demo-site",
        "source_kind": "github",
        "source_path": "/tmp/demo-site",
        "repo": "acme-labs/demo-site",
        "stack": StackFacts(
            kinds=["python"],
            run_hint="python hello.py",
            manifests_absent=["package.json", "requirements.txt"],
        ),
        "has_ci": False,
        "open_issues": [IssueRef(number=9, title="Add a changelog")],
        "recently_closed": [DoneRef(number=1, title="Add a CONTRIBUTING.md", age_days=2)],
        "recently_merged": [DoneRef(number=4, title="Add CONTRIBUTING.md", age_days=2)],
        "github_facts": True,
    }
    base.update(over)
    return ProjectProfile.model_validate(base)


def _plan(*items: PlanItem, section: str = "features") -> StructuredSprintPlan:
    return StructuredSprintPlan.model_validate(
        {"goal": "g", section: [i.model_dump() for i in items]}
    )


def _reasons(item: PlanItem, profile: ProjectProfile | None = None, lookup=None) -> list[str]:
    return [v.reason for v in grounding_violations(_plan(item), profile or _profile(), lookup)]


# ---- the beta user's Sprint 20 items -------------------------------------


def test_confirming_ci_that_does_not_exist_is_ungrounded() -> None:
    item = PlanItem(
        title="Confirm CI pipeline is live and green on main",
        acceptance_criteria="A passing GitHub Actions run is visible on main.",
    )
    # D3: "Confirm ..." with no recorded scope is also pure verification,
    # and D4: it records no planned scope at all.
    assert _reasons(item) == [
        "assumes CI exists, but the repo has no CI workflow",
        "pure verification with nothing to change (names no file, records no scope)",
        "records no planned scope (files) and names no file it changes",
    ]


def test_closing_an_issue_that_is_already_closed_is_ungrounded() -> None:
    item = PlanItem(
        title="Ship final CONTRIBUTING.md and close issue #1",
        acceptance_criteria="GitHub issue #1 is closed via the merged PR.",
    )
    assert _reasons(item) == ["plans work on #1, which is already closed"]


def test_node_tooling_on_a_python_repo_is_ungrounded() -> None:
    item = PlanItem(
        title="Set up CI",
        rationale="Add a workflow with actions/setup-node that runs npm test.",
    )
    reasons = _reasons(item)
    assert any("npm" in r and "(node)" in r and "python" in r for r in reasons)


def test_a_runbook_claiming_live_ci_and_required_checks_is_ungrounded() -> None:
    item = PlanItem(
        title="Write the release runbook",
        acceptance_criteria="Runbook explains the required status check that gates merges.",
    )
    assert _reasons(item) == [
        "assumes CI exists, but the repo has no CI workflow",
        "records no planned scope (files) and names no file it changes",
    ]


# ---- what stays ------------------------------------------------------------


def test_adding_the_first_ci_workflow_is_grounded() -> None:
    item = PlanItem(
        title="Add a GitHub Actions workflow that runs python hello.py",
        acceptance_criteria="Done when the workflow run is green on main.",
    )
    assert _reasons(item) == []


def test_adding_a_manifest_for_the_repos_own_stack_is_grounded() -> None:
    assert _reasons(PlanItem(title="Add requirements.txt with pinned versions")) == []
    assert _reasons(PlanItem(title="Add pytest tests for hello.py")) == []


def test_mentioning_done_work_as_history_is_grounded() -> None:
    item = PlanItem(
        title="Add a changelog (#9)",
        rationale="Builds on PR #4, which already shipped the contributor guide. #1 was closed.",
    )
    assert _reasons(item) == []


def test_working_an_open_issue_is_grounded() -> None:
    assert _reasons(PlanItem(title="Fix #9: add a changelog")) == []


def test_mixed_stacks_flag_neither() -> None:
    profile = _profile(stack=StackFacts(kinds=["node", "python"]))
    assert _reasons(PlanItem(title="Run npm test and pytest", files=["hello.py"]), profile) == []


def test_unknown_stack_and_existing_ci_skip_those_checks() -> None:
    profile = _profile(stack=StackFacts(), has_ci=True)
    assert (
        _reasons(PlanItem(title="Keep CI green; run npm audit", files=["hello.py"]), profile) == []
    )


# ---- references the profile doesn't know -------------------------------------


def test_a_number_github_does_not_know_is_ungrounded() -> None:
    lookup = {77: "missing", 78: "merged_pr", 79: None}.get
    assert _reasons(PlanItem(title="Fix #77", files=["hello.py"]), lookup=lookup) == [
        "#77 doesn't exist in the repo"
    ]
    assert _reasons(PlanItem(title="Land PR #78", files=["hello.py"]), lookup=lookup) == [
        "treats PR #78 as pending, but it is already merged"
    ]
    assert (
        _reasons(PlanItem(title="Fix #79", files=["hello.py"]), lookup=lookup) == []
    )  # unreadable: not a fact


def test_without_github_facts_references_are_not_judged() -> None:
    profile = _profile(github_facts=False)
    assert (
        _reasons(
            PlanItem(title="Close issue #1", files=["hello.py"]),
            profile,
            lookup=lambda _n: "missing",
        )
        == []
    )


def test_lookups_are_capped_and_a_failing_lookup_is_unknown() -> None:
    calls: list[int] = []

    def lookup(n: int) -> str:
        calls.append(n)
        raise RuntimeError("rate limited")

    title = " ".join(f"fix #{n}" for n in range(100, 100 + MAX_LOOKUPS + 5))
    assert _reasons(PlanItem(title=title, files=["hello.py"]), lookup=lookup) == []
    assert len(calls) == MAX_LOOKUPS


def test_subtasks_are_checked_and_dropping_keeps_the_rest() -> None:
    bad = PlanItem(title="Contributor flow", subtasks=[PlanItem(title="Close issue #1")])
    good = PlanItem(title="Add a changelog")
    plan = _plan(bad, good)
    kept, dropped = drop_ungrounded(plan, grounding_violations(plan, _profile()))
    assert [i.title for i in kept.features] == ["Add a changelog"]
    assert dropped == [
        '"Contributor flow" (plans work on #1, which is already closed; '
        "records no planned scope (files) and names no file it changes)"
    ]


# ---- in the planning crew ------------------------------------------------------


def _manifest():
    from minions.models.manifest import load_manifest

    return load_manifest(REPO_ROOT / "projects" / "demo.yaml")


def _json(*titles: str) -> str:
    return json.dumps({"goal": "g", "docs": [{"title": t} for t in titles]})


def test_the_retry_is_told_the_violations(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def retry(**kwargs: object) -> str:
        seen.update(kwargs)
        return _json("Add a changelog")

    monkeypatch.setattr(
        planning, "_run_debate_planning_pipeline", lambda **_k: _json("Close issue #1")
    )
    monkeypatch.setattr(planning, "_retry_manager_synthesis", retry)
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    assert any("#1, which is already closed" in v for v in seen["violations"])  # type: ignore[union-attr]
    assert decision.structured_plan is not None
    assert [i.title for i in decision.structured_plan.docs] == ["Add a changelog"]
    assert "Dropped" not in decision.rationale


def test_what_still_contradicts_the_facts_is_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = _json("Close issue #1", "Add a changelog")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **_k: out)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: None)
    decision = run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    assert decision.structured_plan is not None
    assert [i.title for i in decision.structured_plan.docs] == ["Add a changelog"]
    assert 'Dropped 1 ungrounded item(s): "Close issue #1"' in decision.rationale
    assert "Close issue #1" not in (decision.diff_or_plan or "")


def test_nothing_grounded_means_no_sprint(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _json("Close issue #1", "Confirm CI is live")
    monkeypatch.setattr(planning, "_run_debate_planning_pipeline", lambda **_k: out)
    monkeypatch.setattr(planning, "_retry_manager_synthesis", lambda **_k: out)
    with pytest.raises(PlanningNothingGroundedError) as err:
        run_planning_crew(_manifest(), dry_run=False, api_key="k", profile=_profile())
    assert len(err.value.dropped) == 2


def test_weekly_planning_records_a_skipped_week(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.notify.console import ConsoleNotifier
    from minions.scheduled import weekly_planning
    from minions.scheduled.weekly_planning import run_weekly_planning

    projects = tmp_path / "projects"
    projects.mkdir()
    src = tmp_path / "demo-site"
    src.mkdir()
    (src / "hello.py").write_text("print(1)\n")
    (projects / "demo-site.yaml").write_text(
        f"name: demo-site\ndescription: t\nsource:\n  kind: local\n  path: {src}\n"
        "  default_branch: main\nweekly_budget_usd: 1.0\nmonthly_budget_usd: 4.0\nowner: t@t\n"
    )

    def refuse(*_a: object, **_k: object) -> None:
        raise PlanningNothingGroundedError(
            project="demo-site",
            dropped=['"Close issue #1" (plans work on #1, which is already closed)'],
        )

    monkeypatch.setattr(weekly_planning, "run_planning_crew", refuse)
    log = tmp_path / "activity.jsonl"
    store = DecisionStore(tmp_path / "decisions.json")
    report = run_weekly_planning(
        projects_dir=projects,
        store=store,
        notifier=ConsoleNotifier(),
        dry_run=True,
        activity_log_path=log,
    )
    [outcome] = report.outcomes
    assert outcome.status == "skipped"
    assert "nothing grounded to plan" in (outcome.error or "")
    assert store.list_all() == []
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    [entry] = [e for e in rows if e["event"] == "sprint_skipped"]
    assert entry["dropped"][0].startswith('"Close issue #1"')
    assert entry["dropped_total"] == 1


def test_weekly_planning_keeps_every_dropped_items_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#488: the record carries each dropped item whole — title and named
    contradiction — not a capped, truncated sample the feed must guess from."""
    from minions.notify.console import ConsoleNotifier
    from minions.scheduled import weekly_planning
    from minions.scheduled.weekly_planning import run_weekly_planning

    projects = tmp_path / "projects"
    projects.mkdir()
    src = tmp_path / "demo-site"
    src.mkdir()
    (src / "hello.py").write_text("print(1)\n")
    (projects / "demo-site.yaml").write_text(
        f"name: demo-site\ndescription: t\nsource:\n  kind: local\n  path: {src}\n"
        "  default_branch: main\nweekly_budget_usd: 1.0\nmonthly_budget_usd: 4.0\nowner: t@t\n"
    )
    long_reason = "plans work on #7, which is already closed; " + "evidence " * 30 + "end"
    dropped = [f'"Item {i}" (plans work on #{i}, which is already closed)' for i in range(1, 10)]
    dropped.append(f'"Long one" ({long_reason})')
    assert len(long_reason) > 200  # the old per-item cap would have severed it

    def refuse(*_a: object, **_k: object) -> None:
        raise PlanningNothingGroundedError(project="demo-site", dropped=dropped)

    monkeypatch.setattr(weekly_planning, "run_planning_crew", refuse)
    log = tmp_path / "activity.jsonl"
    store = DecisionStore(tmp_path / "decisions.json")
    run_weekly_planning(
        projects_dir=projects,
        store=store,
        notifier=ConsoleNotifier(),
        dry_run=True,
        activity_log_path=log,
    )
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    [entry] = [e for e in rows if e["event"] == "sprint_skipped"]
    assert entry["dropped_total"] == 10
    assert entry["dropped"] == dropped


def test_github_ref_state_reads_issues_prs_and_missing_numbers() -> None:
    from types import SimpleNamespace

    from minions.github.client import GitHubClient, GitHubError

    items = {
        1: {"state": "closed"},
        2: {"state": "open"},
        3: {"state": "closed", "pull_request": {"merged_at": "2026-12-09T00:00:00Z"}},
        4: {"state": "closed", "pull_request": {"merged_at": None}},
        5: {"state": "open", "pull_request": {}},
    }

    def request(_method: str, path: str, **_k: object) -> SimpleNamespace:
        n = int(path.rsplit("/", 1)[1])
        if n == 404:
            raise GitHubError("not found", status_code=404)
        if n == 500:
            raise GitHubError("boom", status_code=500)
        return SimpleNamespace(json=lambda: items[n])

    gh = GitHubClient.__new__(GitHubClient)
    gh.repo = "acme-labs/demo-site"
    gh._request = request  # type: ignore[method-assign,assignment]
    assert [gh.ref_state(n) for n in (1, 2, 3, 4, 5, 404, 500)] == [
        "closed_issue", "open_issue", "merged_pr", "closed_pr", "open_pr", "missing", None,
    ]  # fmt: skip
