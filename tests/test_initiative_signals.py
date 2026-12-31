"""Crew initiative phase 2 (#337): signal collectors, no LLM."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from minions.github.client import GitHubClient
from minions.initiative import collectors as col
from minions.initiative.collect import (
    CollectContext,
    Collector,
    HealthSample,
    LearningFact,
    MissingInputError,
    collect_signals,
)
from minions.initiative.models import Signal
from minions.models.manifest import Manifest
from minions.preflight.models import PreflightConfig, PreflightReport, PreflightStepResult

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"


def _manifest(**over: Any) -> Manifest:
    raw: dict[str, Any] = {
        "name": "demo-app",
        "description": "demo",
        "source": {"kind": "github", "repo": "acme/demo-app", "default_branch": "main"},
        "weekly_budget_usd": 5,
        "monthly_budget_usd": 20,
        "owner": "owner@example.test",
        "tenant_id": TENANT,
    }
    raw.update(over)
    return Manifest.model_validate(raw)


class FakeGitHub:
    """The read-only GitHub slice, with canned answers."""

    def __init__(self, **kw: Any) -> None:
        self.sha = "abc123def4567890"
        self.check_runs: list[dict[str, Any]] = kw.get("check_runs", [])
        self.statuses: list[dict[str, Any]] = kw.get("statuses", [])
        self.workflow_runs: list[dict[str, Any]] = kw.get("workflow_runs", [])
        self.prs: list[dict[str, Any]] = kw.get("prs", [])
        self.pr_ci: dict[int, str] = kw.get("pr_ci", {})
        self.issues: list[dict[str, Any]] = kw.get("issues", [])
        self.merged: list[dict[str, Any]] = kw.get("merged", [])
        self.branches: list[str] = kw.get("branches", [])
        self.repo_files: dict[str, str] = kw.get("files", {})

    def get_branch_ref(self, branch: str) -> Any:
        return SimpleNamespace(name=branch, sha=self.sha)

    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]:
        return self.check_runs

    def list_commit_statuses(self, sha: str) -> list[dict[str, Any]]:
        return self.statuses

    def list_workflow_runs(self, *, branch: str, per_page: int = 50) -> list[dict[str, Any]]:
        return self.workflow_runs

    def list_open_pull_requests(self, *, per_page: int = 50) -> list[dict[str, Any]]:
        return self.prs

    def get_pr_check_status(self, number: int) -> tuple[str | None, str | None]:
        return self.pr_ci.get(number), None

    def list_issues_least_recently_updated(self, *, per_page: int = 100) -> list[dict[str, Any]]:
        return self.issues

    def list_merged_pull_requests(self, **kw: Any) -> list[dict[str, Any]]:
        return self.merged

    def list_branches(self, *, prefix: str | None = None) -> list[Any]:
        return [SimpleNamespace(name=b, sha="x") for b in self.branches]

    def list_files(self, *, branch: str) -> list[str]:
        return sorted(self.repo_files)

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self.repo_files.get(path)


def _ctx(**kw: Any) -> CollectContext:
    args: dict[str, Any] = {"manifest": _manifest(), "tenant_id": TENANT, "now": NOW}
    args.update(kw)
    return CollectContext(**args)


# ---- the runner ------------------------------------------------------------------


def _sig(ctx: CollectContext, key: str, source: str = "x") -> Signal:
    return ctx.signal(source, key=(key,), title=key, evidence=[], strength=0.3)


def test_runner_skips_collectors_whose_inputs_are_missing() -> None:
    ctx = _ctx()
    result = collect_signals(ctx, col.DEFAULT_COLLECTORS)
    assert result.signals == []
    skipped = {r.name: r.skipped for r in result.reports}
    assert skipped["ci"] == "no github"
    assert skipped["health"] == "no samples"
    assert skipped["preflight"] == "no checks"
    assert skipped["hotspots"] == "no dossier, github"


def test_one_failing_or_slow_collector_never_fails_the_sweep() -> None:
    def boom(ctx: CollectContext) -> list[Signal]:
        raise RuntimeError("api down")

    def slow(ctx: CollectContext) -> list[Signal]:
        time.sleep(1.0)
        return [_sig(ctx, "late")]

    def needs_gh(ctx: CollectContext) -> list[Signal]:
        ctx.github()
        return []

    def fine(ctx: CollectContext) -> list[Signal]:
        return [_sig(ctx, "a"), _sig(ctx, "a"), _sig(ctx, "b")]

    result = collect_signals(
        _ctx(),
        [
            Collector("boom", boom),
            Collector("slow", slow, timeout=0.1),
            Collector("needs_gh", needs_gh),
            Collector("fine", fine),
        ],
    )
    by = {r.name: r for r in result.reports}
    assert by["boom"].error == "RuntimeError: api down"
    assert by["slow"].error == "timed out after 0.1s"
    assert by["needs_gh"].skipped == "no github"
    assert by["fine"].signals == 2  # the duplicate signature is dropped
    assert [s.title for s in result.signals] == ["a", "b"]


def test_signatures_are_stable_across_runs() -> None:
    gh = FakeGitHub(check_runs=[{"name": "test", "status": "completed",
                                 "conclusion": "failure", "html_url": "u"}])  # fmt: skip
    a = collect_signals(_ctx(gh=gh), [Collector("ci", col.collect_ci)])
    b = collect_signals(_ctx(gh=gh), [Collector("ci", col.collect_ci)])
    assert [s.signature for s in a.signals] == [s.signature for s in b.signals]
    assert a.evidence_ids() == b.evidence_ids()


def test_missing_input_error_names_the_input() -> None:
    with pytest.raises(MissingInputError, match="github"):
        _ctx().github()


# ---- health -------------------------------------------------------------------------


def _sample(path: str, days_ago: float, ok: bool, status: int | None = 404) -> HealthSample:
    return HealthSample(
        check_path=path, ts=NOW - timedelta(days=days_ago), ok=ok,
        status_code=200 if ok else status, sample_id=f"{path}-{days_ago}",
    )  # fmt: skip


def test_a_check_that_never_passed_for_three_days_is_stuck() -> None:
    samples = [_sample("/health", d, False) for d in (4, 2, 0)]
    samples += [_sample("/", d, True) for d in (4, 0)]
    stuck = col.stuck_checks(samples, NOW)
    assert [(p, why.split(" since")[0]) for p, why, _ in stuck] == [("/health", "has never passed")]


def test_new_or_recovered_checks_are_not_stuck() -> None:
    young = [_sample("/new", d, False) for d in (2, 1, 0)]
    recovered = [_sample("/r", 9, False), _sample("/r", 8, False), _sample("/r", 0, True)]
    assert col.stuck_checks(young + recovered, NOW) == []


def test_a_week_long_failure_streak_is_stuck_but_a_short_one_is_not() -> None:
    long_streak = [_sample("/api", 10, True)] + [_sample("/api", d, False, 500) for d in (8, 4, 0)]
    short = [_sample("/b", 3, True)] + [_sample("/b", d, False) for d in (2, 1, 0)]
    stuck = col.stuck_checks(long_streak + short, NOW)
    assert [p for p, _, _ in stuck] == ["/api"]


def test_health_signal_cites_the_latest_sample() -> None:
    samples = [_sample("/health", d, False) for d in (5, 0)]
    (s,) = col.collect_health(_ctx(health_samples=lambda: samples))
    assert s.source == "health" and s.strength == 1.0
    assert s.title.startswith("Health check /health has never passed since")
    assert s.title.endswith("(got 404)")
    assert s.evidence[0].ref == "/health-0" and s.evidence[0].quote == "/health -> 404"


# ---- ci and workflows ---------------------------------------------------------------


def test_ci_reports_failing_checks_and_statuses_on_head() -> None:
    gh = FakeGitHub(
        check_runs=[
            {"name": "test", "status": "completed", "conclusion": "failure", "html_url": "u1"},
            {"name": "lint", "status": "completed", "conclusion": "success", "html_url": "u2"},
            {"name": "e2e", "status": "completed", "conclusion": "cancelled", "html_url": "u3"},
            {"name": "build", "status": "in_progress", "conclusion": "", "html_url": "u4"},
        ],
        statuses=[
            {
                "context": "Vercel",
                "state": "failure",
                "target_url": "v",
                "description": "Build failed",
            },
            {"context": "codecov", "state": "success", "target_url": "c", "description": ""},
        ],
    )
    titles = [s.title for s in col.collect_ci(_ctx(gh=gh))]
    assert titles == ["CI check 'test' fails on main", "'Vercel' reports failure on main"]


def _run(name: str, event: str, conclusion: str, n: int) -> dict[str, Any]:
    return {"id": n, "name": name, "event": event, "status": "completed",
            "conclusion": conclusion, "html_url": f"https://ex.test/runs/{n}", "created_at": ""}  # fmt: skip


def test_workflows_flags_scheduled_jobs_failing_in_a_row() -> None:
    gh = FakeGitHub(
        workflow_runs=[  # newest first
            _run("Daily monitor", "schedule", "failure", 9),
            _run("CI", "push", "failure", 8),
            _run("Daily monitor", "schedule", "failure", 7),
            _run("Weekly", "schedule", "failure", 6),
            _run("Weekly", "schedule", "success", 5),
            _run("CI", "push", "failure", 4),
            _run("Daily monitor", "schedule", "success", 3),
        ]
    )
    (s,) = col.collect_workflows(_ctx(gh=gh))
    assert s.title == "Workflow 'Daily monitor' failed its last 2 runs"
    assert s.evidence[0].ref == "https://ex.test/runs/9"
    assert s.facts["failures_in_a_row"] == 2


# ---- dependabot -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "delta"),
    [
        ("1.2.3", "1.2.4", "patch"),
        ("1.2.3", "1.3.0", "minor"),
        ("1.9", "2.0", "major"),
        ("v4.0.1", "v4.0.2", "patch"),
        ("abc", "1.0", "unknown"),
    ],  # fmt: skip
)
def test_semver_delta(old: str, new: str, delta: str) -> None:
    assert col.semver_delta(old, new) == delta


def test_dependabot_reviews_bot_prs_only() -> None:
    gh = FakeGitHub(
        prs=[
            {"number": 41, "title": "Bump next from 15.1.2 to 15.1.3", "user": "dependabot[bot]"},
            {"number": 42, "title": "Fix the header", "user": "someone"},
            {"number": 43, "title": "Bump react from 18.3.1 to 19.0.0", "user": "dependabot[bot]"},
        ],
        pr_ci={41: "success", 43: "failure"},
    )
    signals = col.collect_dependabot(_ctx(gh=gh))
    assert [s.title for s in signals] == [
        "dependabot: next 15.1.2 -> 15.1.3 (patch, CI success)",
        "dependabot: react 18.3.1 -> 19.0.0 (major, CI failure)",
    ]
    assert signals[0].facts["delta"] == "patch"
    assert signals[0].evidence[0].ref == "#41"


# ---- hotspots ------------------------------------------------------------------------------

DOSSIER = """# Project dossier

## Architecture
Go API.

## Hot spots

### 1. JWT middleware absent on protected routes
Routes register with a TODO (`api/cmd/server/main.go:30-33`).

### 2. Retired module still referenced
See `src/legacy/old.ts:10`.

### 3. Line beyond the end of the file
See `api/cmd/server/main.go:999`.

## Tech debt
- something (`api/other.go`)
"""


def test_hot_spot_items_reads_the_section_only() -> None:
    items = col.hot_spot_items(DOSSIER)
    assert [t for t, _ in items] == [
        "JWT middleware absent on protected routes",
        "Retired module still referenced",
        "Line beyond the end of the file",
    ]


def test_hot_spot_items_falls_back_to_bullets() -> None:
    md = "## Hot spots\n- Slow query in `db/q.sql`\n  more detail\n- Second one\n## Next\n"
    assert [t for t, _ in col.hot_spot_items(md)] == ["Slow query in db/q.sql", "Second one"]


def test_hotspots_keep_only_what_is_still_true_at_head() -> None:
    gh = FakeGitHub(files={"api/cmd/server/main.go": "\n".join(f"line {n}" for n in range(40))})
    signals = col.collect_hotspots(_ctx(gh=gh, dossier_markdown=lambda: DOSSIER))
    assert [s.title for s in signals] == ["Hot spot: JWT middleware absent on protected routes"]
    assert signals[0].evidence[0].ref == "api/cmd/server/main.go:30"


# ---- todo --------------------------------------------------------------------------------------


def _git_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                ["add", "-A"], ["commit", "-q", "-m", "init"]):  # fmt: skip
        subprocess.run(["git", "-C", str(root), *cmd], check=True)
    return root


def test_todo_groups_markers_by_file_and_skips_docs_and_vendored(tmp_path: Path) -> None:
    repo = _git_repo(
        tmp_path / "r",
        {
            "src/a.py": "x = 1  # TODO: tidy\ny = 2  # FIXME: wrong\nz = 3  # TODO(sam) again\nw = 4  # TODO or a wrapped comment\n",
            "src/b.ts": "// TODO: one\n",
            "README.md": "TODO: write docs\n",
            "vendor/lib.js": "// TODO vendored\n",
            "src/c.py": "todo_list = []  # lowercase is not a marker\n",
            "src/d.py": 'n = 1  # TODO/FIXME hits, prose about markers\nx = "# TODO: in a string"\n',
        },
    )
    signals = col.collect_todo(_ctx(repo_root=repo))
    assert [s.title for s in signals] == [
        "3 TODO/FIXME marker(s) in src/a.py",
        "1 TODO/FIXME marker(s) in src/b.ts",
    ]
    assert signals[0].strength == 0.4 and signals[1].strength == 0.3
    assert signals[0].evidence[1].ref == "src/a.py:2"
    assert signals[0].evidence[1].quote == "y = 2  # FIXME: wrong"
    assert signals[0].facts["oldest"] is not None  # a full clone has blame dates


# ---- preflight -------------------------------------------------------------------------------


def test_error_locations_reads_common_formats() -> None:
    out = "\n".join([
        "src/app.ts(12,5): error TS2339: Property 'x' does not exist",
        "src/lib/util.py:40: error: Incompatible types",
        "./web/page.tsx:7:3  Unexpected any  @typescript-eslint/no-explicit-any",
        "src/lib/util.py:40: error: duplicate location",
        "Found 3 errors",
    ])  # fmt: skip
    assert col.error_locations(out) == [
        ("src/app.ts", 12, "5): error TS2339: Property 'x' does not exist"),
        ("src/lib/util.py", 40, "error: Incompatible types"),
        ("web/page.tsx", 7, "3  Unexpected any  @typescript-eslint/no-explicit-any"),
    ]


def _step(step: str, ok: bool, out: str = "") -> PreflightStepResult:
    return PreflightStepResult(step=step, command=f"run {step}", exit_code=0 if ok else 1,
                               stdout_tail=out, ok=ok)  # type: ignore[arg-type]  # fmt: skip


def _report(*steps: PreflightStepResult) -> PreflightReport:
    return PreflightReport(project="demo-app", commit_sha="abc", network_posture="allow_install_only",
                           steps=list(steps), ok=all(s.ok for s in steps))  # type: ignore[arg-type]  # fmt: skip


def test_preflight_turns_failed_checks_into_signals(tmp_path: Path) -> None:
    report = _report(
        _step("install", True),
        _step("typecheck", False, "src/a.ts(3,1): error TS1: bad"),
        _step("lint", False, "lint crashed with no locations"),
    )
    signals = col.collect_preflight(_ctx(repo_root=tmp_path, run_checks=lambda: report))
    assert [s.title for s in signals] == [
        "Typecheck fails at HEAD: 1 location(s)",
        "Lint fails at HEAD: see output",
    ]
    assert signals[0].evidence[0].ref == "src/a.ts:3"
    assert signals[1].evidence[0].kind == "fact"


def test_a_failed_install_is_one_signal(tmp_path: Path) -> None:
    report = _report(_step("install", False, "npm ERR! 404"))
    (s,) = col.collect_preflight(_ctx(repo_root=tmp_path, run_checks=lambda: report))
    assert s.title == "Install fails at HEAD: run install" and s.strength == 1.0


def test_run_checks_runs_only_the_asked_steps_and_keeps_going(tmp_path: Path) -> None:
    from minions.preflight.runner import run_checks

    repo = _git_repo(tmp_path / "r", {"package.json": json.dumps({"scripts": {}})})
    manifest = SimpleNamespace(
        name="demo-app",
        preflight=PreflightConfig(
            install="true",
            typecheck="echo 'src/a.ts(1,1): error TS1: bad'; false",
            build="echo SHOULD-NOT-RUN; false",
            test="echo SHOULD-NOT-RUN; false",
            lint="echo 'src/b.ts:2:1 bad'; false",
            network="allow",
        ),
    )
    report = run_checks(manifest=manifest, repo_clone=repo)
    assert [(s.step, s.ok) for s in report.steps] == [
        ("install", True), ("typecheck", False), ("lint", False),
    ]  # fmt: skip
    assert "SHOULD-NOT-RUN" not in "".join(s.stdout_tail for s in report.steps)


# ---- docs --------------------------------------------------------------------------------------------


def test_docs_flags_missing_scripts_and_broken_links() -> None:
    readme = (
        "Run `pnpm install` then `pnpm dev` and `npm run lint:fix`.\n"
        "See [setup](docs/setup.md), [the api](src/api/), [gone](docs/old.md),\n"
        "[site](https://example.test) and [anchor](#top).\n"
    )
    gh = FakeGitHub(
        files={
            "README.md": readme,
            "package.json": json.dumps({"scripts": {"dev": "next dev"}}),
            "docs/setup.md": "Back to [readme](../README.md) or [missing](./nope.md).",
            "src/api/route.ts": "",
        }
    )
    titles = [s.title for s in col.collect_docs(_ctx(gh=gh))]
    assert titles == [
        "README.md tells readers to run scripts package.json doesn't have: lint:fix",
        "README.md links to 1 file(s) that don't exist",
        "docs/setup.md links to 1 file(s) that don't exist",
    ]


# ---- hygiene --------------------------------------------------------------------------------------------


def test_hygiene_batches_stale_unlabelled_and_leftover_branches() -> None:
    old = (NOW - timedelta(days=45)).isoformat()
    new = (NOW - timedelta(days=1)).isoformat()
    gh = FakeGitHub(
        issues=[
            {"number": 1, "title": "Old bug", "updated_at": old, "labels": ["type:bug"]},
            {"number": 2, "title": "Old idea", "updated_at": old, "labels": []},
            {"number": 3, "title": "Fresh", "updated_at": new, "labels": ["type:docs"]},
        ],
        merged=[
            {"number": 9, "title": "x", "head": "feat/done"},
            {"number": 8, "title": "y", "head": "feat/deleted"},
        ],  # fmt: skip
        branches=["main", "feat/done", "feat/open"],
    )
    signals = col.collect_hygiene(_ctx(gh=gh))
    assert [s.title for s in signals] == [
        "2 open issue(s) untouched for 30+ days",
        "1 open issue(s) have no labels",
        "1 branch(es) still exist after their PR merged",
    ]
    assert [e.ref for e in signals[2].evidence] == ["feat/done"]


# ---- learning ---------------------------------------------------------------------------------------------


def test_learning_flags_a_lesson_learned_three_times() -> None:
    facts = [
        LearningFact(
            f"PR review for decision {i}a3f9c2b1 blocked: CI status UNKNOWN",
            "process",
            "principal_engineer",
            NOW,
        )  # fmt: skip
        for i in range(3)
    ] + [LearningFact("Owner prefers short PRs", "preference", "manager", NOW)] * 4
    (s,) = col.collect_learning(_ctx(learning_facts=lambda: facts))
    assert s.title.startswith("Learned 3 times: PR review for decision")
    assert len(s.evidence) == 3


# ---- readers and the GitHub reads ----------------------------------------------------------------------------


def test_readers_are_tenant_scoped_and_off_without_a_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from minions.initiative import readers

    src = (REPO_ROOT / "src/minions/initiative/readers.py").read_text()
    assert src.count("WHERE tenant_id = %s AND project = %s") == 2
    assert "tenant_scope(tenant_id)" in src
    monkeypatch.setattr(readers, "has_database_url", lambda: False)
    assert readers.health_samples_reader(TENANT, "p") is None
    assert readers.learning_facts_reader(TENANT, "p") is None


def test_github_signal_reads_parse_the_api() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/actions/runs"):
            assert request.url.params["branch"] == "main"
            return httpx.Response(200, json={"workflow_runs": [
                {"id": 5, "name": "Daily", "event": "schedule", "status": "completed",
                 "conclusion": "failure", "html_url": "u", "created_at": "t"}]})  # fmt: skip
        if path.endswith("/status"):
            return httpx.Response(200, json={"statuses": [
                {"context": "Vercel", "state": "failure", "target_url": "v"}]})  # fmt: skip
        if path.endswith("/check-runs"):
            return httpx.Response(200, json={"check_runs": [
                {"name": "t", "status": "completed", "conclusion": "failure", "html_url": "h"}]})  # fmt: skip
        if path.endswith("/pulls"):
            return httpx.Response(200, json=[
                {"number": 3, "title": "Bump x", "user": {"login": "dependabot[bot]"},
                 "head": {"ref": "dep/x", "sha": "s"}, "html_url": "p", "created_at": "c"}])  # fmt: skip
        if path.endswith("/issues"):
            assert request.url.params["direction"] == "asc"
            return httpx.Response(200, json=[
                {"number": 1, "title": "i", "updated_at": "u", "labels": [{"name": "bug"}]},
                {"number": 2, "title": "pr", "updated_at": "u", "labels": [], "pull_request": {}}])  # fmt: skip
        raise AssertionError(path)

    gh = GitHubClient(token="t", repo="acme/demo", transport=httpx.MockTransport(handler))
    assert gh.list_workflow_runs(branch="main")[0]["conclusion"] == "failure"
    assert gh.list_commit_statuses("sha")[0]["context"] == "Vercel"
    assert gh.list_commit_check_runs("sha")[0]["name"] == "t"
    assert gh.list_open_pull_requests()[0]["user"] == "dependabot[bot]"
    assert gh.list_issues_least_recently_updated() == [
        {"number": 1, "title": "i", "updated_at": "u", "labels": ["bug"]}
    ]
