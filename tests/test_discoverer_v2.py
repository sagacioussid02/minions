"""Dossier v2 sections and citations (openspec dossier-at-onboarding D2-D4; task 3)."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.crews import discoverer
from minions.crews.discoverer import (
    CREW_VERSION,
    DossierVerificationError,
    RepoReadings,
    _sections_in_markdown,
    assemble_dossier,
    dossier_version,
    render_branching_section,
    run_discoverer,
    verify_dossier,
)
from minions.dossiers.agreements import WorkingAgreement
from minions.dossiers.analysis import owner_answers_for, with_agreements
from minions.dossiers.digest import parse_sections
from minions.models.dossier import REQUIRED_SECTION_ORDER_V2, DossierDraft, DossierSection
from minions.models.manifest import Manifest

DEFAULT = WorkingAgreement(
    "Pull requests target `main`", "stated", "github:default-branch", "default_branch"
)
PROTECTED = WorkingAgreement(
    "`main` is protected and requires 1 approving review",
    "stated",
    "branch-protection:main",
    "protection",
)
DEPLOY = WorkingAgreement(
    "Production deploys from `release` (deploy.yml)",
    "stated",
    ".github/workflows/deploy.yml:3-5",
    "deploy",
)
MERGES = WorkingAgreement(
    "Changes reach `release` by merging `main` into it (4 recent merges)",
    "inferred",
    "commits:main->release",
    "merge_pattern",
)
AGREEMENTS = (DEFAULT, PROTECTED, DEPLOY, MERGES)

WORKFLOW = "name: Deploy\non:\n  push:\n    branches:\n      - release\njobs:\n  ship:\n    runs-on: x\n    steps:\n      - run: vercel deploy\n"


def _repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "x.py").write_text("# line\n" * 50)
    (root / ".github" / "workflows").mkdir(parents=True)
    (root / ".github" / "workflows" / "deploy.yml").write_text(WORKFLOW)
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@t"],
        ["config", "user.name", "T"],
        ["add", "."],
        ["commit", "-q", "-m", "init"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True)
    sha = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    return root, sha


def _readings(root: Path, sha: str, **over: Any) -> RepoReadings:
    base = RepoReadings(
        project="tiny", root=root, commit_sha=sha, tree_summary="", package_files="",
        ci_files="", infra_files="", readme_excerpt="", recent_commits="",
        high_churn_files="", todo_top_files="", agreements=AGREEMENTS,
        owner_answers="## Purpose\nA tiny app for tests.",
    )  # fmt: skip
    return replace(base, **over)


def _v2(sha: str, *, purpose: str = "", branching: str | None = None, extra: str = "") -> str:
    branching = render_branching_section(AGREEMENTS) if branching is None else branching
    return (
        f"---\ncommit_sha: {sha}\ncrew: {CREW_VERSION}\n---\n\n"
        f"# Purpose\nA tiny app for tests (`owner:onboarding`). {purpose}\n\n"
        "# Functional requirements\nPrints lines (`src/x.py:1-3`).\n\n"
        "# Non-functional requirements\nNone stated (`src/x.py:1`).\n\n"
        "# Build & run\nRun the module (`src/x.py:1`).\n\n"
        "# Infra & deploy topology\nDeploys with Vercel (`.github/workflows/deploy.yml:10`).\n\n"
        f"{branching}\n\n"
        "# Architecture\nOne file (`src/x.py:1`).\n\n"
        "# Data model & flows\nNo data (`src/x.py:1`).\n\n"
        "# Security posture\nNothing to protect (`src/x.py:1`).\n\n"
        "# Hot spots\n`src/x.py:1`.\n\n"
        "# Tech-debt register\n`src/x.py:2`.\n\n"
        f"# Recent incidents (last 90d)\nNone (`src/x.py:1`). {extra}\n\n"
        "# Open questions for operator\nNone.\n"
    )


def _verify(md: str, root: Path, sha: str, **over: Any) -> discoverer.VerifierResult:
    kw: dict[str, Any] = {"agreements": AGREEMENTS, "owner_answers": "answers"}
    kw.update(over)
    return verify_dossier(md, root=root, commit_sha=sha, **kw)


def test_a_v2_dossier_with_matching_agreements_verifies(tmp_path: Path) -> None:
    root, sha = _repo(tmp_path)
    result = _verify(_v2(sha), root, sha)
    assert result.ok, result.log
    assert dossier_version(_v2(sha)) == "discoverer/v2"
    assert _sections_in_markdown(_v2(sha)) == list(REQUIRED_SECTION_ORDER_V2)


def test_the_branching_section_restates_the_agreements_with_inferred_marked() -> None:
    text = render_branching_section(AGREEMENTS)
    assert text.splitlines()[0] == "# Branching & working agreements"
    assert (
        "- Changes reach `release` by merging `main` into it (4 recent merges) (inferred) "
        "(`commits:main->release`)" in text
    )
    assert "- Pull requests target `main` (`github:default-branch`)" in text
    assert render_branching_section(()) == ""


def test_v2_requires_the_new_sections_in_order(tmp_path: Path) -> None:
    root, sha = _repo(tmp_path)
    no_branching = _v2(sha, branching="")
    result = _verify(no_branching, root, sha)
    assert not result.ok
    assert "Branching & working agreements" in result.log


@pytest.mark.parametrize(
    ("branching", "why"),
    [
        (
            "# Branching & working agreements\n\n- Releases are cut every Friday.",
            "branching claim with no matching agreement",
        ),
        (
            "# Branching & working agreements\n\n- Changes reach `release` by merging `main` (`commits:main->release`)",
            "inferred agreement not marked (inferred)",
        ),
        (
            "# Branching & working agreements\n\n- `develop` is protected (`branch-protection:develop`)",
            "no working agreement says so",
        ),
    ],
)
def test_a_branching_claim_must_restate_an_agreement(
    tmp_path: Path, branching: str, why: str
) -> None:
    root, sha = _repo(tmp_path)
    result = _verify(_v2(sha, branching=branching), root, sha)
    assert not result.ok
    assert why in result.log


def test_a_branching_claim_may_cite_the_workflow_lines_it_restates(tmp_path: Path) -> None:
    root, sha = _repo(tmp_path)
    branching = (
        "# Branching & working agreements\n\n"
        "- Production deploys from `release` (`.github/workflows/deploy.yml:3-5`)"
    )
    assert _verify(_v2(sha, branching=branching), root, sha).ok


def test_the_owner_may_be_cited_only_in_purpose_and_only_with_answers(tmp_path: Path) -> None:
    root, sha = _repo(tmp_path)
    outside = _v2(sha, extra="The owner says so (`owner:onboarding`).")
    result = _verify(outside, root, sha)
    assert not result.ok and "only the Purpose section may cite the owner" in result.log

    no_answers = _verify(_v2(sha), root, sha, owner_answers="")
    assert not no_answers.ok and "no onboarding answers" in no_answers.log


def test_a_v1_dossier_still_verifies_and_reads(tmp_path: Path) -> None:
    root, sha = _repo(tmp_path)
    v1 = (
        f"---\ncommit_sha: {sha}\ncrew: discoverer/v1\n---\n\n"
        "# Architecture\n`src/x.py:1`\n\n# Data model & flows\n`src/x.py:1`\n\n"
        "# Infra & deploy topology\n`src/x.py:1`\n\n# Security posture\n`src/x.py:1`\n\n"
        "# Hot spots\n`src/x.py:1`\n\n# Tech-debt register\n`src/x.py:1`\n\n"
        "# Recent incidents (last 90d)\n`src/x.py:1`\n\n# Open questions for operator\nNone.\n"
    )
    assert verify_dossier(v1, root=root, commit_sha=sha).ok
    assert DossierSection.PURPOSE not in _sections_in_markdown(v1)
    # The planning digest reads sections by name from both versions.
    assert parse_sections(v1)["architecture"] == "`src/x.py:1`"
    assert parse_sections(_v2(sha))["architecture"] == "One file (`src/x.py:1`)."


def test_assembly_follows_the_v2_order() -> None:
    readings = _readings(Path("/tmp"), "abc1234")
    out = assemble_dossier(
        readings=readings,
        product_md="# Purpose\np",
        devops_md="# Build & run\nb\n\n# Infra & deploy topology\ni",
        branching_md=render_branching_section(AGREEMENTS),
        architect_md="# Architecture\na",
        security_md="# Security posture\ns",
        principal_md="# Hot spots\nh",
    )
    assert "crew: discoverer/v2" in out
    order = [
        "# Purpose",
        "# Build & run",
        "# Infra",
        "# Branching",
        "# Architecture",
        "# Security",
        "# Hot spots",
    ]
    positions = [out.index(h) for h in order]
    assert positions == sorted(positions)


def test_the_discoverer_retries_once_with_the_verifiers_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, sha = _repo(tmp_path)
    bad = _v2(sha, extra="See `src/missing.py:3`.")
    calls: list[str | None] = []

    def produce(_m: Any, _r: Any, _k: str, *, feedback: str | None) -> str:
        calls.append(feedback)
        return bad if len(calls) == 1 else _v2(sha)

    monkeypatch.setattr(discoverer, "_produce", produce)

    class _M:
        name = "tiny"

    draft = run_discoverer(_M(), api_key="k", dry_run=False, readings=_readings(root, sha))  # type: ignore[arg-type]
    assert draft is not None and draft.crew_version == "discoverer/v2"
    assert calls[0] is None
    assert calls[1] is not None and "src/missing.py" in calls[1]

    calls.clear()
    monkeypatch.setattr(discoverer, "_produce", lambda *_a, **_k: (calls.append("x"), bad)[1])
    with pytest.raises(DossierVerificationError):
        run_discoverer(_M(), api_key="k", dry_run=False, readings=_readings(root, sha))  # type: ignore[arg-type]
    assert len(calls) == 2


# ---- wiring the readers into the analysis -----------------------------------------


class _GH:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def get_branch_protection(self, branch: str) -> dict[str, Any] | None:
        return {"required_pull_request_reviews": {"required_approving_review_count": 2}}

    def recent_merge_subjects(self, branch: str, *, limit: int = 200) -> list[str]:
        self.asked.append(branch)
        return ["Merge branch 'main' into release"] * 3 if branch == "release" else []


def _manifest() -> Manifest:
    return Manifest.model_validate(
        {
            "name": "tiny",
            "description": "d",
            "source": {"kind": "github", "repo": "acme/tiny", "default_branch": "main"},
            "weekly_budget_usd": 5,
            "monthly_budget_usd": 20,
            "owner": "owner@example.test",
        }
    )


def test_the_analysis_reads_the_agreements_and_the_owners_answers(tmp_path: Path) -> None:
    root, sha = _repo(tmp_path)
    gh = _GH()
    plain = _readings(root, sha, agreements=(), owner_answers="")
    out = with_agreements(plain, _manifest(), gh=gh, owner_answers="the owner's words")
    assert gh.asked == ["main", "release"]
    assert [a.topic for a in out.agreements] == [
        "default_branch",
        "protection",
        "deploy",
        "merge_pattern",
    ]
    assert out.owner_answers == "the owner's words"
    # No GitHub client: the repo's own files only.
    local = with_agreements(plain, _manifest(), gh=None)
    assert [a.topic for a in local.agreements] == ["default_branch", "deploy"]


def test_the_owners_answers_come_from_the_newest_qa_draft() -> None:
    now = datetime(2026, 12, 8, tzinfo=UTC)

    def draft(version: str, md: str, age: int) -> DossierDraft:
        return DossierDraft(
            project="tiny", commit_sha="onboarding", markdown=md,
            crew_version=version, generated_at=now - timedelta(days=age),
        )  # fmt: skip

    drafts = [
        draft("onboarding-qa/v1", "old", 3),
        draft("onboarding-qa/v1", "new", 1),
        draft("discoverer/v1", "crew", 0),
    ]
    assert owner_answers_for(drafts) == "new"
    assert owner_answers_for([]) == ""
