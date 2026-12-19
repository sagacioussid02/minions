"""#169: a saved PR reference that isn't on the project's repo is flagged."""

from __future__ import annotations

from pathlib import Path

import pytest

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.pr_url_check import pr_url_mismatch, pr_url_repo

REPO = "acme-labs/demo-site"


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("https://github.com/acme-labs/demo-site/pull/5", REPO),
        ("https://github.com/acme-labs/demo-site/pull/5/files", REPO),
        ("https://github.com/acme-labs/demo-site/pull/5#issuecomment-1", REPO),
        ("https://github.com/acme-labs/my_repo.js/pull/12", "acme-labs/my_repo.js"),
    ],
)
def test_pr_urls_on_the_project_repo_parse(url: str, repo: str) -> None:
    assert pr_url_repo(url) == repo


def test_a_pr_on_the_projects_own_repo_is_not_flagged() -> None:
    assert pr_url_mismatch("https://github.com/acme-labs/demo-site/pull/5", REPO) is None
    # Owner/repo comparison is case-insensitive, like GitHub's.
    assert pr_url_mismatch("https://github.com/Acme-Labs/Demo-Site/pull/5", REPO) is None


def test_a_pr_on_another_repo_is_flagged_with_both_names() -> None:
    reason = pr_url_mismatch("https://github.com/acme-labs/other-site/pull/5", REPO)
    assert (
        reason
        == "pr_url points at acme-labs/other-site, not the project's repo acme-labs/demo-site"
    )


@pytest.mark.parametrize(
    "url",
    [
        "PR #5 on acme-labs/demo-site",
        "https://example.com/acme-labs/demo-site/pull/5",
        "https://github.com/acme-labs/demo-site/issues/5",
        "https://github.com/acme-labs/demo-site/pull/",
    ],
)
def test_text_that_is_not_a_github_pr_url_is_flagged(url: str) -> None:
    assert pr_url_mismatch(url, REPO) == f"pr_url is not a GitHub pull request URL on {REPO}"


def test_nothing_to_check_without_a_url_or_a_repo() -> None:
    assert pr_url_mismatch(None, REPO) is None
    assert pr_url_mismatch("https://github.com/x/y/pull/1", None) is None


def _result(pr_url: str | None, *, dry_run: bool = False) -> EngineerResult:
    return EngineerResult(decision_id="d-1", pr_url=pr_url, pr_number=5, dry_run=dry_run)


def test_saving_a_run_on_another_repo_keeps_it_with_the_flag(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    record = store.save(
        _result("https://github.com/acme-labs/hello-site/pull/5"), project="demo-site", repo=REPO
    )
    assert record.pr_url == "https://github.com/acme-labs/hello-site/pull/5"  # kept, not dropped
    assert record.pr_url_unverified == (
        "pr_url points at acme-labs/hello-site, not the project's repo acme-labs/demo-site"
    )
    reread = store.get("d-1")
    assert reread is not None
    assert reread.pr_url_unverified == record.pr_url_unverified


def test_saving_a_run_on_the_project_repo_is_not_flagged(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    record = store.save(
        _result("https://github.com/acme-labs/demo-site/pull/5"), project="demo-site", repo=REPO
    )
    assert record.pr_url_unverified is None


def test_a_dry_run_summary_or_an_unknown_repo_is_never_flagged(tmp_path: Path) -> None:
    store = EngineerRunStore(tmp_path / "runs.json")
    dry = store.save(_result("[dry-run] would open a PR", dry_run=True), project="p", repo=REPO)
    assert dry.pr_url_unverified is None
    legacy = store.save(_result("https://github.com/x/y/pull/1"), project="p")
    assert legacy.pr_url_unverified is None
