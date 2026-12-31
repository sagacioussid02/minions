"""Stage classifier, fact collection, launch brief (always-busy-crew task 4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from minions.launch.onboard import (
    brief_guidance,
    classify_manifest,
    ensure_stage,
    needs_brief,
    needs_stage,
)
from minions.launch.stage import (
    SIGNALS,
    StageFacts,
    classify_stage,
    collect_stage_facts,
)
from minions.models.manifest import LaunchBrief, Manifest

TID = "11111111-1111-1111-1111-111111111111"


def _facts(**kw: bool | int | None) -> StageFacts:
    base: dict[str, Any] = {
        "has_entrypoint": False, "entrypoint_detail": "", "has_tests": False, "has_ci": False,
        "has_deploy": False, "deploy_detail": "", "commit_count": 0, "readme_runs": False,
        "source_lines": 0,
    }  # fmt: skip
    base.update(kw)
    return StageFacts(**base)


def test_seven_signals_each_counts_once() -> None:
    v = classify_stage(_facts())
    assert [s.signal for s in v.evidence] == list(SIGNALS) and v.score == 0
    for kw in (
        {"has_entrypoint": True}, {"has_tests": True}, {"has_ci": True}, {"has_deploy": True},
        {"commit_count": 20}, {"readme_runs": True}, {"source_lines": 500},
    ):  # fmt: skip
        assert classify_stage(_facts(**kw)).score == 1


def test_thresholds() -> None:
    two = classify_stage(_facts(has_tests=True, has_ci=True))
    three = classify_stage(_facts(has_tests=True, has_ci=True, has_deploy=True))
    four = classify_stage(_facts(has_tests=True, has_ci=True, has_deploy=True, readme_runs=True))
    assert (two.stage, three.stage, four.stage) == ("fresh", "unknown", "poc_ready")
    assert classify_stage(_facts(commit_count=19)).score == 0
    assert classify_stage(_facts(source_lines=499)).score == 0


def test_unreadable_signal_is_not_met_and_says_so() -> None:
    v = classify_stage(_facts(commit_count=None))
    sig = next(s for s in v.evidence if s.signal == "commits")
    assert not sig.met and sig.detail == "could not be read"


def test_collect_facts_from_a_tree(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print(1)\n" * 600)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a(): pass\n")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    (tmp_path / "vercel.json").write_text("{}")
    (tmp_path / "README.md").write_text("# App\n\n## Getting started\n\nrun it\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "big.js").write_text("x\n" * 5000)  # ignored
    f = collect_stage_facts(tmp_path, commit_count=25)
    assert f.has_entrypoint and f.has_tests and f.has_ci and f.has_deploy and f.readme_runs
    assert f.source_lines is not None and 600 <= f.source_lines < 700
    assert classify_stage(f).stage == "poc_ready"


def test_empty_repo_is_fresh(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# new\n")
    v = classify_stage(collect_stage_facts(tmp_path, commit_count=2))
    assert v.stage == "fresh" and v.score == 0


def _manifest(**kw: Any) -> Manifest:
    base: dict[str, Any] = {
        "name": "demo", "description": "d", "owner": "o@example.com",
        "source": {"kind": "github", "repo": "acme-labs/demo-site"},
        "weekly_budget_usd": 10, "monthly_budget_usd": 40, "tenant_id": TID,
    }  # fmt: skip
    base.update(kw)
    return Manifest(**base)


def test_existing_tenants_are_never_classified_or_asked() -> None:
    m = _manifest()  # launch_eligible defaults to False
    assert not needs_stage(m) and not needs_brief(m)
    assert ensure_stage(m, gh=None) is m


def test_founder_projects_are_never_classified() -> None:
    m = _manifest(tenant_id=None, launch_eligible=True)
    assert not needs_stage(m)


def test_brief_needed_only_for_fresh_eligible_without_one() -> None:
    assert needs_stage(_manifest(launch_eligible=True))
    assert needs_brief(_manifest(launch_eligible=True, stage="fresh"))
    assert not needs_brief(_manifest(launch_eligible=True, stage="poc_ready"))
    b = LaunchBrief(goal="a habit tracker", poc_means="log a habit and see a streak")
    assert not needs_brief(_manifest(launch_eligible=True, stage="fresh", launch_brief=b))
    assert needs_brief(
        _manifest(launch_eligible=True, stage="fresh", launch_brief=LaunchBrief(goal="  "))
    )


def test_brief_guidance_tags_lines_for_citation() -> None:
    b = LaunchBrief(goal="a habit tracker", poc_means="log a habit")
    g = brief_guidance(_manifest(stage="fresh", launch_brief=b))
    assert "[brief:goal] a habit tracker" in g and "[brief:poc] log a habit" in g
    assert brief_guidance(_manifest(stage="poc_ready", launch_brief=b)) == ""
    assert brief_guidance(_manifest(stage="fresh")) == ""


def test_ensure_stage_classifies_and_saves_once(tmp_path: Path, monkeypatch: Any) -> None:
    (tmp_path / "README.md").write_text("# new\n")
    saved: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "minions.launch.onboard.save_stage", lambda t, n, v: saved.append((t, n, v.stage)) or True
    )
    m = _manifest(launch_eligible=True)
    import minions.launch.onboard as ob

    verdict = classify_manifest(m, gh=None, root=tmp_path)
    monkeypatch.setattr(ob, "classify_manifest", lambda _m, gh: verdict)
    out = ensure_stage(m, gh=None)
    assert out.stage == "fresh" and out.stage_source == "classified"
    assert len(out.stage_evidence) == 7
    assert saved == [(TID, "demo", "fresh")]
    assert ensure_stage(out, gh=None) is out  # already classified: untouched


def test_ensure_stage_survives_a_failure(monkeypatch: Any) -> None:
    import minions.launch.onboard as ob

    def boom(_m: Manifest, gh: Any) -> Any:
        raise RuntimeError("clone failed")

    monkeypatch.setattr(ob, "classify_manifest", boom)
    m = _manifest(launch_eligible=True)
    assert ensure_stage(m, gh=None) is m
