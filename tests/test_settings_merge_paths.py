"""Both merge paths ask the project's settings first (project-settings task 3).

Same PR, two settings, two outcomes, no other difference.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.activity import ActivityEntry
from minions.approval.store import DecisionStore
from minions.autonomy.review import shadow_pass
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    PRReviewerAssignment,
)
from minions.github.models import PullRequest
from minions.models.manifest import load_active_manifests
from minions.runs.mirror import MirroredEngineerRunStore, merge_run_id
from minions.runs.store import RunStore
from minions.scheduled.pr_review_loop import run_pr_review_loop
from minions.settings.derive import derived_settings, load_settings
from minions.settings.model import Consent, Permissions, ProjectSettings
from minions.settings.permit import ActionContext, may
from minions.settings.store import SettingsStore
from tests.test_autonomy_gates import SRC, TEST
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _FakeGH, _run_record, _save_record

FOUNDER = "11111111-1111-1111-1111-111111111111"
NOW = datetime.now(tz=UTC)
CREW = ProjectSettings(
    permissions=Permissions(
        merge="crew_low_medium", consent=Consent.granted(NOW - timedelta(days=1))
    )
)
OWNER = ProjectSettings(permissions=Permissions(merge="owner_only"))
PROTECTED = {"filename": ".github/workflows/ci.yml", "additions": 2, "deletions": 0}


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)


def _sweep(
    tmp_path: Path, settings: ProjectSettings | None, gh: _FakeGH
) -> tuple[Any, EngineerRunRecord]:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=21))
    store = SettingsStore(tmp_path / "settings.json")
    if settings is not None:
        store.save(FOUNDER, "Demo", settings, by="owner", expected_version=0)
    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, settings_store=store,
    )  # fmt: skip
    after = runs.get(str(decision.id))
    assert after is not None
    return report, after


def test_same_pr_two_settings_two_outcomes(tmp_path: Path) -> None:
    crew_gh, owner_gh = _FakeGH({21: ("success", None)}), _FakeGH({21: ("success", None)})
    crew_report, crew_rec = _sweep(tmp_path / "a", CREW, crew_gh)
    owner_report, owner_rec = _sweep(tmp_path / "b", OWNER, owner_gh)

    assert crew_gh.merge_calls == [21] and crew_report.merged == 1
    assert crew_rec.review_status == "merged" and crew_rec.merge_refused_by is None

    assert owner_gh.merge_calls == [] and owner_report.handoff == 1
    assert owner_rec.owner_must_merge and owner_rec.merge_refused_by == "permissions.merge"
    assert "you merge every pull request" in (owner_rec.merge_blocked_reason or "")
    assert "Left for you to merge" in owner_gh.comments[-1][1]


def test_a_high_risk_pr_goes_to_the_owner_even_when_the_crew_may_merge(tmp_path: Path) -> None:
    gh = _FakeGH({21: ("success", None)}, files=[PROTECTED])
    _, rec = _sweep(tmp_path, CREW, gh)
    assert gh.merge_calls == []
    assert rec.owner_must_merge and "High-risk" in (rec.merge_blocked_reason or "")


def test_unreadable_files_count_as_high_risk(tmp_path: Path) -> None:
    class Blind(_FakeGH):
        def list_pull_request_files(self, *, number: int, **_: Any) -> list[dict[str, Any]]:
            raise RuntimeError("GitHub is down")

    gh = Blind({21: ("success", None)})
    _, rec = _sweep(tmp_path, CREW, gh)
    assert gh.merge_calls == [] and rec.owner_must_merge


def test_a_founder_project_with_nothing_saved_no_longer_merges_low_risk(
    tmp_path: Path,
) -> None:
    # Task 5 (D1): founder manifests derive active consent unconditionally,
    # so derived-only is not an opt-in — the review-loop merge now requires
    # a saved record, and the read state is on the run record.
    gh = _FakeGH({21: ("success", None)})
    report, rec = _sweep(tmp_path, None, gh)
    assert gh.merge_calls == [] and report.merged == 0
    assert rec.owner_must_merge and rec.merge_refused_by == "permissions.consent"
    assert "consent must be saved" in (rec.merge_blocked_reason or "")
    assert rec.consent_read_state == "derived:active"


def test_a_founder_project_with_nothing_saved_stops_high_risk(tmp_path: Path) -> None:
    gh = _FakeGH({21: ("success", None)}, files=[PROTECTED])
    _, rec = _sweep(tmp_path, None, gh)
    assert gh.merge_calls == []
    assert "consent must be saved" in (rec.merge_blocked_reason or "")


def test_a_refusal_is_a_policy_failure_at_merge_permit_on_the_merge_run(tmp_path: Path) -> None:
    decisions = DecisionStore(tmp_path / "decisions.json")
    run_store = RunStore(tmp_path / "run_records.json")
    runs = MirroredEngineerRunStore(EngineerRunStore(tmp_path / "runs.json"), run_store)
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=21))  # type: ignore[arg-type]
    store = SettingsStore(tmp_path / "settings.json")
    store.save(FOUNDER, "Demo", OWNER, by="owner", expected_version=0)
    run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions,
        engineer_runs_store=runs,  # type: ignore[arg-type]
        open_github_client=lambda _m: _FakeGH({21: ("success", None)}), settings_store=store,
    )  # fmt: skip
    rec = runs.get(str(decision.id))
    assert rec is not None and rec.merge_attempted_at is not None and rec.pr_url
    merge = run_store.get(
        FOUNDER, merge_run_id(FOUNDER, rec.pr_url, rec.merge_attempted_at.isoformat())
    )
    assert merge is not None and merge.state == "failed" and merge.failure is not None
    assert (merge.failure.step, merge.failure.kind) == ("merge.permit", "policy")


# ---- the tenant autonomy path ------------------------------------------------


def _shadow(permit: Any) -> tuple[Any, list[ActivityEntry]]:
    rec = EngineerRunRecord(
        decision_id="d1", project="Demo", completed_at=NOW,
        pr_url="https://github.com/x/Demo/pull/7", pr_number=7, pr_state="open",
        review_status="crew_approved", reviewed_head_sha="abc",
        reviewers=[PRReviewerAssignment(role="ttl", agent_id="a", display_name="A", status="approved")],
    )  # fmt: skip

    class GH:
        def __enter__(self) -> GH:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def get_pull_request(self, n: int) -> PullRequest:
            return PullRequest(
                number=n, title="t", state="open", head="b", head_sha="abc",
                base="main", draft=False, html_url="u", labels=[],
            )  # fmt: skip

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [SRC, TEST]

        def get_pr_check_status(self, n: int) -> tuple[str, None]:
            return "success", None

    events: list[ActivityEntry] = []
    report = shadow_pass(
        tenant_id="t1", records=[rec], open_github=lambda _p: GH(),
        planner_risk=lambda _d: "low", save=lambda _r: None,
        record_activity=events.append, mode="shadow", budget_ok=lambda _p: True,
        merge_permit=permit,
    )  # fmt: skip
    return report, events


def _settings_permit(settings: ProjectSettings) -> Any:
    return lambda _rec, risk: may(settings, "merge_pr", ActionContext(effective_risk=risk))


def test_tenant_path_same_pr_two_settings_two_outcomes() -> None:
    crew, crew_events = _shadow(_settings_permit(CREW))
    owner, owner_events = _shadow(_settings_permit(OWNER))
    assert (crew.would_merge, crew.left_for_owner) == (1, 0)
    assert (owner.would_merge, owner.left_for_owner) == (0, 1)
    gates = {g["gate"]: g for g in (owner_events[0].extra or {})["gates"]}
    assert gates["settings"]["passed"] is False
    assert "you merge every pull request" in gates["settings"]["detail"]
    assert {g["gate"] for g in (crew_events[0].extra or {})["gates"]} >= {"settings"}


def test_tenant_path_unreadable_settings_never_merge() -> None:
    def broken(_rec: Any, _risk: str) -> Any:
        raise RuntimeError("store down")

    report, _ = _shadow(broken)
    assert report.left_for_owner == 1 and report.would_merge == 0


# ---- what an unsaved project is treated as -------------------------------------


def _manifest(**over: Any) -> Any:
    m = next(iter(load_active_manifests(PROJECTS_DIR).values()))
    return m.model_copy(update=over)


def test_derived_settings_follow_the_backfill_table() -> None:
    founder = derived_settings(_manifest(tenant_id=None), NOW)
    assert founder.permissions.merge == "crew_low_medium"
    assert (
        founder.permissions.consent is not None
        and founder.permissions.consent.state(NOW) == "active"
    )

    active = _manifest(
        tenant_id="t1", autonomy_consented_at=NOW - timedelta(days=1),
        autonomy_expires_at=NOW + timedelta(days=29), autonomy_paused=False,
    )  # fmt: skip
    assert derived_settings(active, NOW).permissions.merge == "crew_low_medium"

    for kw in (
        {"autonomy_consented_at": None},
        {"autonomy_consented_at": NOW - timedelta(days=40), "autonomy_expires_at": NOW - timedelta(days=10)},
        {"autonomy_consented_at": NOW - timedelta(days=1), "autonomy_expires_at": NOW + timedelta(days=29),
         "autonomy_paused": True},
    ):  # fmt: skip
        s = derived_settings(_manifest(tenant_id="t1", **kw), NOW)
        assert s.permissions.merge == "owner_only", kw
        assert s.permissions.sprint_plans == "owner_approves"


def test_a_saved_row_wins_over_derived_and_an_unreadable_store_falls_back(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    m = _manifest(tenant_id=None)
    assert load_settings(store, FOUNDER, m).source == "derived"
    store.save(FOUNDER, m.name, OWNER, by="owner", expected_version=0)
    loaded = load_settings(store, FOUNDER, m)
    assert (loaded.source, loaded.settings.permissions.merge) == ("saved", "owner_only")

    class Broken:
        def get(self, *_a: Any) -> Any:
            raise RuntimeError("down")

    # Task 5: an unreadable store is its own outcome, not a silent "derived".
    broken = load_settings(Broken(), FOUNDER, m)  # type: ignore[arg-type]
    assert broken.source == "unreadable" and broken.read_error is not None
    assert "down" in broken.read_error


# ---- task 5: consent is read from the settings -----------------------------------


def test_consent_is_read_from_saved_settings_over_the_manifest(tmp_path: Path) -> None:
    from minions.settings.derive import settings_consent

    store = SettingsStore(tmp_path / "s.json")
    granted = _manifest(
        tenant_id="t1", autonomy_consented_at=NOW - timedelta(days=1),
        autonomy_expires_at=NOW + timedelta(days=29),
    )  # fmt: skip
    # Task 5: settings_consent returns a ConsentRead — state AND source.
    read = settings_consent(store, "t1", granted, NOW)
    assert (read.state, read.source, read.live) == ("active", "derived", False)
    assert read.gate_state == "derived"  # derived active never reads as live consent
    store.save("t1", granted.name, OWNER, by="owner", expected_version=0)
    read = settings_consent(store, "t1", granted, NOW)
    assert (read.state, read.source) == ("none", "saved")  # the saved row wins
    paused = ProjectSettings(
        permissions=Permissions(
            merge="crew_low", consent=Consent.granted(NOW).model_copy(update={"paused": True})
        )
    )
    store.save("t1", granted.name, paused, by="owner", expected_version=1)
    read = settings_consent(store, "t1", granted, NOW)
    assert (read.state, read.source, read.live) == ("paused", "saved", False)
