"""project-direction A1: a project's baseline is a fact record, written once."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from minions.baseline.backfill import backfill_baselines
from minions.baseline.capture import capture_from_profile, facts_from_paths, reconstruct
from minions.baseline.model import BaselineFacts, ProjectBaseline
from minions.baseline.store import BaselineStore
from minions.models.manifest import Manifest
from minions.onboarding.profile import is_ci_path
from tests.test_plan_grounding import _profile
from tests.test_planning_facts import _manifest

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _m(tmp_path: Path, tenant: str | None = "t-1") -> Manifest:
    m = _manifest(tmp_path)
    return m.model_copy(update={"tenant_id": tenant, "stage": "poc_ready"})


class _GH:
    def __init__(self, paths: list[str], sha: str | None = "abc1234def") -> None:
        self.paths = paths
        self.sha = sha
        self.asked: list[tuple[str, datetime]] = []

    def commit_before(self, *, branch: str, until: datetime) -> str | None:
        self.asked.append((branch, until))
        return self.sha

    def get_tree_entries(self, sha: str) -> dict[str, tuple[str, str]]:
        return dict.fromkeys(self.paths, ("100644", "x"))


TREE = [
    "README.md",
    "package.json",
    "src/index.ts",
    "src/money.ts",
    "src/money.test.ts",
    ".github/workflows/ci.yml",
    "node_modules/left-pad/index.js",
    "docs/guide.md",
]


def test_facts_from_a_tree_follow_the_profile_rules() -> None:
    f = facts_from_paths(TREE, stage="poc_ready")
    assert f.languages == {"ts": 3}  # node_modules skipped
    assert f.package_files == ["package.json"]
    assert f.ci_files == [".github/workflows/ci.yml"]
    assert (f.has_ci, f.has_tests, f.has_readme) == (True, True, True)
    assert f.open_issues is None  # not knowable from a tree


def test_a_nested_readme_is_not_the_repo_readme() -> None:
    assert facts_from_paths(["docs/README.md", "main.go"]).has_readme is False


def test_ci_paths() -> None:
    assert is_ci_path(".github/workflows/ci.yaml")
    assert is_ci_path(".gitlab-ci.yml")
    assert not is_ci_path(".github/dependabot.yml")
    assert not is_ci_path("ci/workflows/x.yml")


def test_capture_writes_once_and_never_rewrites(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path / "b.json")
    m = _m(tmp_path)
    prof = _profile(has_ci=False, has_tests=True, has_readme=True, languages={"py": 2})
    assert capture_from_profile(store, m, prof) is True
    later = _profile(has_ci=True, has_tests=True, has_readme=True, languages={"py": 9})
    assert capture_from_profile(store, m, later) is False
    b = store.get("t-1", "demo-site")
    assert b is not None and b.source == "onboarding"
    assert b.facts.has_ci is False and b.facts.languages == {"py": 2}
    assert b.facts.stage == "poc_ready"


def test_capture_without_a_tenant_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    store = BaselineStore(tmp_path / "b.json")
    assert capture_from_profile(store, _m(tmp_path, tenant=None), _profile()) is False


def test_founder_projects_use_the_founder_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", "founder")
    store = BaselineStore(tmp_path / "b.json")
    assert capture_from_profile(store, _m(tmp_path, tenant=None), _profile()) is True
    assert store.get("founder", "demo-site") is not None


def test_capture_never_raises(tmp_path: Path) -> None:
    class Broken:
        def get(self, *_: object) -> None:
            raise RuntimeError("db down")

        def save_if_absent(self, *_: object) -> bool:
            raise AssertionError

    assert capture_from_profile(Broken(), _m(tmp_path), _profile()) is False  # type: ignore[arg-type]


def test_reconstruct_reads_the_tree_before_the_first_proposal(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path / "b.json")
    gh = _GH(TREE)
    m = _m(tmp_path)
    assert reconstruct(store, m, gh, before=T0, dry_run=True).startswith("would write")  # type: ignore[arg-type]
    assert store.get("t-1", "demo-site") is None
    assert reconstruct(store, m, gh, before=T0, dry_run=False) == "written: abc1234"  # type: ignore[arg-type]
    assert gh.asked[-1] == ("main", T0)
    b = store.get("t-1", "demo-site")
    assert b is not None and b.source == "reconstructed" and b.head_sha == "abc1234def"
    assert b.facts.has_tests is True


def test_reconstruct_never_overwrites_an_onboarding_baseline(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path / "b.json")
    store.save_if_absent(
        ProjectBaseline(
            tenant_id="t-1", project="demo-site", source="onboarding", facts=BaselineFacts()
        )
    )
    out = reconstruct(store, _m(tmp_path), _GH(TREE), before=T0, dry_run=False)  # type: ignore[arg-type]
    assert out == "skipped: already has a baseline"


def test_backfill_reports_each_project_and_survives_errors(tmp_path: Path) -> None:
    store = BaselineStore(tmp_path / "b.json")
    ok = _m(tmp_path)
    no_proposal = ok.model_copy(update={"name": "new-one"})
    broken = ok.model_copy(update={"name": "broken"})

    def first(m: Manifest) -> datetime | None:
        if m.name == "broken":
            raise RuntimeError("boom")
        return None if m.name == "new-one" else T0

    out = dict(
        backfill_baselines(
            {"a": ok, "b": no_proposal, "c": broken},
            store,
            open_github=lambda _m: _GH(TREE),  # type: ignore[arg-type,return-value]
            first_proposal_at=first,
            dry_run=False,
        )
    )
    assert out["a"] == "written: abc1234"
    assert out["b"].startswith("skipped: no sprint proposal")
    assert out["c"].startswith("error: RuntimeError")
