"""Working agreement readers (openspec dossier-at-onboarding D3; task 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from minions.dossiers.agreements import (
    MergeHistory,
    Protection,
    WorkingAgreement,
    contributing_agreements,
    count_merges,
    deploy_agreements,
    history_branches,
    merge_pattern_agreements,
    parse_merge,
    protection_agreements,
    read_working_agreements,
)
from minions.github.client import GitHubClient


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


RELEASE_DEPLOY = """\
name: Deploy
on:
  push:
    branches:
      - release
  workflow_dispatch:
jobs:
  ship:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: npx vercel deploy --prod
"""

CI_ONLY = """\
name: CI
on:
  push:
    branches: [main]
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: pytest
"""


# ---- fixture: deploys from a feature branch ----------------------------------------


def test_a_release_branch_deploy_is_stated_with_the_workflow_lines(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/deploy.yml", RELEASE_DEPLOY)
    _write(tmp_path, ".github/workflows/ci.yml", CI_ONLY)
    (a,) = deploy_agreements(tmp_path)
    assert a.kind == "stated" and a.topic == "deploy"
    assert a.text == "Production deploys from `release` (deploy.yml)"
    # The push key through the branch it names.
    assert a.evidence == ".github/workflows/deploy.yml:3-5"
    assert history_branches(tmp_path, "main") == ["main", "release"]


def test_merges_from_main_into_release_are_inferred_with_a_commits_citation() -> None:
    history = MergeHistory(
        by_branch={
            "release": [
                "Merge branch 'main' into release",
                "Merge pull request #41 from acme/main",
                "Merge remote-tracking branch 'origin/main' into release",
                "Merge pull request #40 from acme/hotfix-1",
            ],
            "main": [
                "Merge pull request #39 from acme/feature-a",
                "Merge pull request #38 from acme/feature-b",
            ],
        }
    )
    (a,) = merge_pattern_agreements(history)
    assert a.kind == "inferred"
    assert a.evidence == "commits:main->release"
    assert a.text == "Changes reach `release` by merging `main` into it (3 recent merges)"
    assert a.render().endswith("(inferred) [commits:main->release]")
    assert count_merges(history.by_branch["release"], "release", "main", "release") == 3


def test_the_feature_branch_scenario_end_to_end(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/deploy.yml", RELEASE_DEPLOY)
    subjects = ["Merge branch 'main' into release"] * 4
    out = read_working_agreements(
        tmp_path, default_branch="main", history=MergeHistory(by_branch={"release": subjects})
    )
    assert [(a.topic, a.kind) for a in out] == [
        ("default_branch", "stated"),
        ("deploy", "stated"),
        ("merge_pattern", "inferred"),
    ]


def test_vercel_deployment_switches_are_stated(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "vercel.json",
        '{\n  "git": {\n    "deploymentEnabled": {\n      "main": false,\n      "release": true\n    }\n  }\n}\n',
    )
    out = deploy_agreements(tmp_path)
    assert [(a.text, a.evidence) for a in out] == [
        ("Vercel deployments are off for `main`", "vercel.json:4-4"),
        ("Vercel deployments are on for `release`", "vercel.json:5-5"),
    ]


def test_a_workflow_that_does_not_deploy_states_nothing(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/ci.yml", CI_ONLY)
    _write(tmp_path, ".github/workflows/broken.yml", "on: [push\n")
    assert deploy_agreements(tmp_path) == []


# ---- fixture: protected main -------------------------------------------------------


API_PROTECTION: dict[str, Any] = {
    "required_pull_request_reviews": {
        "required_approving_review_count": 1,
        "require_code_owner_reviews": False,
    },
    "required_status_checks": {"checks": [{"context": "ci"}, {"context": "lint"}]},
    "required_linear_history": {"enabled": True},
}


def test_protected_main_is_stated_from_the_api() -> None:
    p = Protection.from_api(API_PROTECTION)
    assert p == Protection(required_reviews=1, required_checks=("ci", "lint"), linear_history=True)
    (a,) = protection_agreements("main", p)
    assert a.text == (
        "`main` is protected and requires 1 approving review, `ci`, `lint` to pass "
        "and a linear history"
    )
    assert a.evidence == "branch-protection:main"


def test_old_style_contexts_and_bare_protection() -> None:
    p = Protection.from_api({"required_status_checks": {"contexts": ["build"]}})
    assert p is not None and p.required_checks == ("build",)
    (bare,) = protection_agreements("main", Protection())
    assert bare.text == "`main` is protected"
    assert Protection.from_api(None) is None
    assert protection_agreements("main", None) == []


def test_the_client_reads_protection_and_merges_without_writing() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/branches/main/protection"):
            return httpx.Response(200, json=API_PROTECTION)
        if request.url.path.endswith("/branches/dev/protection"):
            return httpx.Response(404, json={"message": "Branch not protected"})
        if request.url.path.endswith("/commits"):
            if request.url.params["page"] == "1":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "parents": [{}, {}],
                            "commit": {"message": "Merge branch 'main' into release\n\nx"},
                        },
                        {"parents": [{}], "commit": {"message": "fix: typo"}},
                    ],
                )
            return httpx.Response(200, json=[])
        return httpx.Response(500)

    gh = GitHubClient(token="t", repo="acme/demo")
    gh._client = httpx.Client(
        base_url="https://api.github.test", transport=httpx.MockTransport(handler)
    )
    assert gh.get_branch_protection("main") == API_PROTECTION
    assert gh.get_branch_protection("dev") is None
    assert gh.recent_merge_subjects("release") == ["Merge branch 'main' into release"]
    assert {m for m, _ in calls} == {"GET"}


# ---- fixture: CONTRIBUTING rules ------------------------------------------------------


CONTRIBUTING = """\
# Contributing

Thanks for helping!

- Open a pull request against `main`; never push to it directly.
- Squash your commits before merging.
- Have fun.

```bash
git push --force  # must not be quoted, it is code
```
"""


def test_contributing_rules_are_quoted_with_their_lines(tmp_path: Path) -> None:
    _write(tmp_path, "CONTRIBUTING.md", CONTRIBUTING)
    _write(
        tmp_path,
        ".github/pull_request_template.md",
        "<!-- describe -->\n- [ ] Tests added or updated for every change\n",
    )
    out = contributing_agreements(tmp_path)
    assert [(a.text, a.evidence) for a in out] == [
        (
            'CONTRIBUTING.md says: "Open a pull request against `main`; never push to it directly."',
            "CONTRIBUTING.md:5-5",
        ),
        ('CONTRIBUTING.md says: "Squash your commits before merging."', "CONTRIBUTING.md:6-6"),
    ]
    assert all(a.kind == "stated" for a in out)


def test_contributing_quotes_are_capped(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "CONTRIBUTING.md",
        "".join(f"- Rule {i}: always run the tests\n" for i in range(20)),
    )
    assert len(contributing_agreements(tmp_path)) == 8


# ---- fixture: no signals ------------------------------------------------------------


def test_a_repo_with_no_signals_has_only_its_default_branch(tmp_path: Path) -> None:
    (only,) = read_working_agreements(tmp_path, default_branch="trunk")
    assert only == WorkingAgreement(
        text="Pull requests target `trunk`",
        kind="stated",
        evidence="github:default-branch",
        topic="default_branch",
    )
    assert history_branches(tmp_path, "trunk") == ["trunk"]


def test_merge_subjects_that_are_not_merges_or_too_rare_infer_nothing() -> None:
    assert parse_merge("fix: Merge branch 'x' into y", "main") is None
    assert parse_merge("Merge branch 'dev'", "main") == ("dev", "main")
    history = MergeHistory(by_branch={"main": ["Merge branch 'dev'"] * 2})
    assert merge_pattern_agreements(history) == []
