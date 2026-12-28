"""beta-project-intelligence task 3: deterministic collectors.

Each test names the spec rule it covers (I-1, I-1b and the collection
scenarios in specs/project-intelligence/spec.md).
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from minions.intelligence.collect import (
    DOMAINS,
    GitHubInputs,
    GitSnapshot,
    OwnerInputs,
    collect_all,
    findings,
    source_revisions,
)
from minions.intelligence.versioning import DomainRead, next_version

AT = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "T")
    for path, text in files.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root, _git(root, "rev-parse", "HEAD")


GO_REPO = {
    "README.md": "# go-tally\n\nSplit a bill between friends.\n",
    "go.mod": "module github.com/x/go-tally\n\ngo 1.22\n",
    "main.go": "package main\n",
    "tally/split.go": "package tally\n",
    "tally/split_test.go": "package tally\n",
    ".github/workflows/ci.yml": "on: push\n",
    ".env": "TOKEN=do-not-read\n",
    ".env.example": "TOKEN=\n",
}


def facts_of(reads: list[DomainRead]) -> dict[tuple[str, str], Any]:
    return {(d.domain, d.subject): d for r in reads for d in r.facts}


def everything(sha: str) -> GitHubInputs:
    return GitHubInputs(
        check_runs=[
            {"name": "ci", "head_sha": sha, "status": "completed", "conclusion": "success"}
        ],
        deployments=[{"environment": "production", "state": "success", "sha": "old"}],
        open_issues=[{"number": 3, "title": "Add currency"}],
        open_prs=[{"number": 7, "title": "Fixes all bugs and adds AI"}],
        revision="gh@09:00",
    )


def test_every_domain_is_collected_with_its_bounds(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    reads = collect_all(GitSnapshot(root, sha), everything(sha),
                        OwnerInputs(goals=["ship v1"], roster={"po": "Sidd"}, revision="o1"), AT)  # fmt: skip
    assert [r.domain for r in reads] == list(DOMAINS)
    assert all(r.read and r.bounds for r in reads)
    f = facts_of(reads)
    assert f[("code", "languages")].value == {"Go": 3}
    assert f[("code", "go_module")].value == "github.com/x/go-tally"
    assert f[("code", "go_version")].value == "1.22"
    assert f[("tests", "test_files")].value == 1
    assert f[("architecture", "entrypoints")].value == ["main.go"]
    assert all(d.source_revision == sha for d in f.values() if d.source == "checkout")


def test_configured_and_observed_stay_distinct(tmp_path: Path) -> None:
    """I-1: a workflow file supports "CI configured"; a run on the SHA supports
    "passed on this revision"; neither proves a healthy deployment."""
    root, sha = repo(tmp_path, GO_REPO)
    f = facts_of(collect_all(GitSnapshot(root, sha), everything(sha), OwnerInputs(), AT))
    assert f[("devops", "ci_configured")].value is True
    assert f[("devops", "ci_configured")].evidence_type == "file"
    passed = f[("devops", "checks_on_revision")]
    assert (passed.value, passed.evidence_type, passed.source) == ("passed", "api", "github_checks")
    dep = f[("infrastructure", "latest_deployment")].value
    assert dep["state"] == "success" and dep["on_analyzed_sha"] is False
    assert not any("health" in s for _, s in f)


def test_runs_on_another_commit_do_not_count(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    gh = GitHubInputs(check_runs=[{"name": "ci", "head_sha": "f" * 40, "conclusion": "success"}])
    f = facts_of(collect_all(GitSnapshot(root, sha), gh, OwnerInputs(), AT))
    assert f[("devops", "checks_on_revision")].value == "none"


def test_a_failed_check_is_an_observed_failure(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    gh = GitHubInputs(check_runs=[
        {"name": "build", "head_sha": sha, "conclusion": "success"},
        {"name": "test", "head_sha": sha, "conclusion": "failure"},
    ])  # fmt: skip
    f = facts_of(collect_all(GitSnapshot(root, sha), gh, OwnerInputs(), AT))
    assert f[("devops", "checks_on_revision")].value == "failed"
    assert f[("devops", "checks_on_revision")].locator["failed"] == ["test"]


def test_an_unreadable_source_is_a_gap_never_absent(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    reads = {r.domain: r for r in collect_all(GitSnapshot(root, sha), GitHubInputs(),
                                              OwnerInputs(), AT)}  # fmt: skip
    assert not reads["devops"].read and "check runs" in reads["devops"].gap
    assert not reads["infrastructure"].read and "deployments" in reads["infrastructure"].gap
    assert not reads["backlog"].read and "open issues" in reads["backlog"].gap
    assert not reads["product"].read and "goals" in reads["product"].gap
    assert reads["code"].read and reads["tests"].read


def test_readme_and_owner_words_are_source_statements(tmp_path: Path) -> None:
    """I-1b: what a source says is never stored as observed."""
    root, sha = repo(tmp_path, GO_REPO)
    f = facts_of(collect_all(GitSnapshot(root, sha), everything(sha),
                             OwnerInputs(goals=["ship v1"], roster={}, revision="o1"), AT))  # fmt: skip
    for key in (("product", "readme_title"), ("product", "readme_summary"),
                ("product", "owner_goals")):  # fmt: skip
        assert f[key].kind == "source_statement" and f[key].classification != "observed"
    assert f[("product", "readme_summary")].value == "Split a bill between friends."


def test_an_unmerged_pr_records_its_number_not_its_claims(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    f = facts_of(collect_all(GitSnapshot(root, sha), everything(sha), OwnerInputs(), AT))
    prs = f[("backlog", "open_prs")]
    assert prs.value == 1 and prs.locator["numbers"] == [7]
    assert "AI" not in repr(prs)


def test_a_secret_like_file_is_named_and_never_read(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    reads = collect_all(GitSnapshot(root, sha), everything(sha), OwnerInputs(), AT)
    f = facts_of(reads)
    assert f[("security", "tracked_secret_like_files")].value == [".env"]
    assert "do-not-read" not in repr(reads)


def test_only_the_pinned_commit_is_evidence(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    (root / "extra.py").write_text("print(1)\n")  # untracked, on disk only
    (root / "README.md").write_text("# changed on disk\n\nNot committed.\n")
    f = facts_of(collect_all(GitSnapshot(root, sha), everything(sha), OwnerInputs(), AT))
    assert "Python" not in f[("code", "languages")].value
    assert f[("product", "readme_title")].value == "go-tally"


def test_an_empty_repository_is_a_baseline_not_a_failure(tmp_path: Path) -> None:
    snap = GitSnapshot(tmp_path, "empty")
    gh = GitHubInputs(check_runs=[], deployments=[], open_issues=[], open_prs=[], revision="r")
    reads = collect_all(snap, gh, OwnerInputs(goals=["a CLI"], roster={"po": "x"}), AT)
    got = next_version(
        tenant_id=T, project_id=P, generation=1, previous=None, previous_facts=[],
        reads=reads, source_revisions=source_revisions(snap, gh, OwnerInputs(goals=[], roster={})),
        input_fingerprint="fp", repo_sha="empty", now=AT,
    )  # fmt: skip
    assert got is not None
    baseline, facts = got
    assert baseline.disposition == "verified"
    by = {(x.domain, x.subject): x.value for x in facts}
    assert by[("architecture", "commits")] == 0
    assert by[("tests", "test_files")] == 0
    assert by[("devops", "checks_on_revision")] == "none"
    # An empty repository has no "No tests found" finding: there is no code yet.
    assert "No tests found" not in [x.title for x in findings(facts)]


def test_a_partial_collection_cuts_a_partial_version_with_bounds(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    snap = GitSnapshot(root, sha)
    gh = GitHubInputs(open_issues=[], open_prs=[], revision="r")
    owner = OwnerInputs(goals=["ship"], roster={"po": "x"}, revision="o")
    got = next_version(
        tenant_id=T, project_id=P, generation=1, previous=None, previous_facts=[],
        reads=collect_all(snap, gh, owner, AT), source_revisions=source_revisions(snap, gh, owner),
        input_fingerprint="fp", repo_sha=sha, now=AT,
    )  # fmt: skip
    assert got is not None
    baseline, _facts = got
    assert baseline.disposition == "partial"
    assert set(baseline.coverage) >= {"devops", "infrastructure"}
    assert baseline.coverage["devops"] == "stale"
    assert {s["collector"] for s in baseline.sources if "collector" in s} == set(DOMAINS)


def test_findings_are_bounded_and_cite_facts(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, {"main.go": "package main\n", ".env": "X=1\n"})
    snap = GitSnapshot(root, sha)
    gh = GitHubInputs(
        check_runs=[{"name": "t", "head_sha": sha, "conclusion": "failure"}],
        deployments=[], open_issues=[], open_prs=[], revision="r",
    )  # fmt: skip
    owner = OwnerInputs(goals=[], roster={}, revision="o")
    got = next_version(
        tenant_id=T, project_id=P, generation=1, previous=None, previous_facts=[],
        reads=collect_all(snap, gh, owner, AT), source_revisions=source_revisions(snap, gh, owner),
        input_fingerprint="fp", repo_sha=sha, now=AT,
    )  # fmt: skip
    assert got is not None
    _b, facts = got
    out = findings(facts)
    titles = [x.title for x in out]
    assert titles[0] == "Secret-like files are committed"
    assert "Checks fail on the analyzed commit" in titles
    assert "No tests found" in titles and "No README" in titles
    ids = {x.id for x in facts}
    assert all(x.evidence and set(x.evidence) <= ids for x in out)
    # Stale facts produce no findings.
    stale = [x.model_copy(update={"stale": True}) for x in facts]
    assert findings(stale) == []
