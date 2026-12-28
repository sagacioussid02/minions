"""beta-project-intelligence task 4: the rubric, with a fixture per rung.

Fixtures are real repositories committed in a temp dir and run through the
collectors, so each score is tied to the evidence that produced it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.intelligence.collect import (
    GitHubInputs,
    GitSnapshot,
    OwnerInputs,
    collect_all,
    source_revisions,
)
from minions.intelligence.model import Fact
from minions.intelligence.rubric import DIMENSIONS, PREDICATES, RUBRIC_VERSION, score_version
from minions.intelligence.versioning import compare, next_version
from tests.test_intelligence_collect import P, T, repo

AT = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


def facts_for(tmp_path: Path, files: dict[str, str] | None, gh: dict[str, Any] | None = None,
              sha_checks: str | None = None) -> list[Fact]:  # fmt: skip
    if files is None:
        root, sha = tmp_path, "empty"
    else:
        tmp_path.mkdir(parents=True, exist_ok=True)
        root, sha = repo(tmp_path, files)
    g = dict(check_runs=[], deployments=[], open_issues=[], open_prs=[], revision="r")
    if sha_checks is not None:
        g["check_runs"] = [{"name": "ci", "head_sha": sha, "conclusion": sha_checks}]
    for k, v in (gh or {}).items():
        g[k] = [dict(x, sha=sha) if x.get("sha") == "HEAD" else x for x in v] if v else v
    inputs = GitHubInputs(**g)
    owner = OwnerInputs(goals=["x"], roster={"po": "x"}, revision="o")
    snap = GitSnapshot(root, sha)
    got = next_version(
        tenant_id=T, project_id=P, generation=1, previous=None, previous_facts=[],
        reads=collect_all(snap, inputs, owner, AT),
        source_revisions=source_revisions(snap, inputs, owner),
        input_fingerprint="fp", repo_sha=sha, now=AT,
    )  # fmt: skip
    assert got is not None
    return got[1]


def scores(facts: list[Fact]) -> dict[str, Any]:
    return {s.dimension: s for s in score_version(tenant_id=T, project_id=P, generation=1,
                                                  baseline_id="b", facts=facts)}  # fmt: skip


GO = {"main.go": "package main\n"}
GO_MOD = {**GO, "go.mod": "module x\n\ngo 1.22\n"}
GO_LOCKED = {**GO_MOD, "go.sum": "x v1 h1:\n"}
GO_TESTED = {**GO_LOCKED, "main_test.go": "package main\n"}
CI = {".github/workflows/ci.yml": "on: push\n"}


@pytest.mark.parametrize(
    ("files", "expected"),
    [(GO, 1), (GO_MOD, 2), (GO_LOCKED, 3), (GO_TESTED, 4)],
)
def test_code_ladder(tmp_path: Path, files: dict[str, str], expected: int) -> None:
    s = scores(facts_for(tmp_path, files))["code"]
    assert (s.state, s.score) == ("scored", expected)
    assert s.rationale == PREDICATES["code"][expected]
    assert s.supporting_fact_ids


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({**GO_LOCKED, ".env": "X=1\n"}, 0),
        (GO_MOD, 1),
        (GO_LOCKED, 2),
        ({**GO_LOCKED, "SECURITY.md": "x\n"}, 3),
        ({**GO_LOCKED, "SECURITY.md": "x\n", ".github/dependabot.yml": "v: 2\n"}, 4),
    ],
)
def test_security_ladder(tmp_path: Path, files: dict[str, str], expected: int) -> None:
    assert scores(facts_for(tmp_path, files))["security"].score == expected


def test_devops_ladder(tmp_path: Path) -> None:
    cases: list[tuple[dict[str, str], str | None, dict[str, Any], int]] = [
        (GO_TESTED, None, {}, 0),
        ({**GO_TESTED, **CI}, None, {}, 1),
        ({**GO_TESTED, **CI}, "failure", {}, 1),
        ({**GO_LOCKED, **CI}, "success", {}, 2),
        ({**GO_TESTED, **CI}, "success", {}, 3),
        ({**GO_TESTED, **CI}, "success",
         {"deployments": [{"state": "success", "sha": "HEAD"}]}, 4),
    ]  # fmt: skip
    for i, (files, checks, gh, expected) in enumerate(cases):
        s = scores(facts_for(tmp_path / str(i), files, gh, checks))["devops"]
        assert s.score == expected, (i, s.rationale)


def test_infrastructure_ladder_and_n_a_for_nothing_to_deploy(tmp_path: Path) -> None:
    docker = {**GO, "Dockerfile": "FROM scratch\n"}
    cases: list[tuple[dict[str, str], dict[str, Any], str, int | None]] = [
        (GO, {}, "n/a", None),
        (docker, {}, "scored", 2),
        (docker, {"deployments": [{"state": "failure", "sha": "HEAD"}]}, "scored", 1),
        (docker, {"deployments": [{"state": "success", "sha": "old"}]}, "scored", 3),
        (docker, {"deployments": [{"state": "success", "sha": "HEAD"}]}, "scored", 4),
    ]
    for i, (files, gh, state, expected) in enumerate(cases):
        s = scores(facts_for(tmp_path / str(i), files, gh))["infrastructure"]
        assert (s.state, s.score) == (state, expected), i


def test_a_missing_permission_is_unknown_never_zero(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, {**GO_TESTED, **CI})
    snap = GitSnapshot(root, sha)
    gh = GitHubInputs(deployments=[], open_issues=[], open_prs=[], revision="r")  # checks unread
    owner = OwnerInputs(goals=[], roster={}, revision="o")
    got = next_version(
        tenant_id=T, project_id=P, generation=1, previous=None, previous_facts=[],
        reads=collect_all(snap, gh, owner, AT), source_revisions=source_revisions(snap, gh, owner),
        input_fingerprint="fp", repo_sha=sha, now=AT,
    )  # fmt: skip
    assert got is not None
    s = scores(got[1])["devops"]
    assert (s.state, s.score) == ("unknown", None)
    assert "devops was not read" in s.rationale


def test_stale_evidence_is_unknown(tmp_path: Path) -> None:
    facts = [f.model_copy(update={"stale": True}) if f.domain == "devops" else f
             for f in facts_for(tmp_path, {**GO_TESTED, **CI}, sha_checks="success")]  # fmt: skip
    s = scores(facts)
    assert s["devops"].state == "unknown" and "stale" in s["devops"].rationale
    assert s["code"].state == "scored"


def test_an_empty_repository_scores_code_n_a(tmp_path: Path) -> None:
    s = scores(facts_for(tmp_path, None))
    assert s["code"].state == "n/a" and "no source code" in s["code"].rationale
    assert s["devops"].score == 0  # no CI is an observed fact, even when empty
    assert s["infrastructure"].state == "n/a"


def test_every_dimension_is_reported_with_one_rubric_version_and_no_overall(tmp_path: Path) -> None:
    out = score_version(tenant_id=T, project_id=P, generation=1, baseline_id="b",
                        facts=facts_for(tmp_path, GO_TESTED))  # fmt: skip
    assert [s.dimension for s in out] == list(DIMENSIONS)
    assert {s.rubric_version for s in out} == {RUBRIC_VERSION}
    unscored = [s for s in out if s.coverage.get("state") == "not_scored"]
    assert {s.dimension for s in unscored} == {
        "architecture", "design", "technology", "functionality", "non_functional",
    }  # fmt: skip
    assert all(s.state == "unknown" and s.rationale for s in unscored)
    assert "overall" not in {s.dimension for s in out}


def test_each_score_below_four_names_one_improvement(tmp_path: Path) -> None:
    out = scores(facts_for(tmp_path, GO_MOD))
    assert out["code"].coverage["improvement"] == "commit a lockfile"


def test_improvement_between_versions_reads_off_the_ladder(tmp_path: Path) -> None:
    before = score_version(tenant_id=T, project_id=P, generation=1, baseline_id="a",
                           facts=facts_for(tmp_path / "a", GO_MOD))  # fmt: skip
    after = score_version(tenant_id=T, project_id=P, generation=1, baseline_id="b",
                          facts=facts_for(tmp_path / "b", GO_TESTED))  # fmt: skip
    trend = compare(before, after)
    assert trend["code"] == "improved"
    assert trend["architecture"] == "unknown"
