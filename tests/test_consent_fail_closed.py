"""Task 5 (crew-ships-end-to-end D1, blocker B1): consent from saved
settings, fail closed.

- The interface distinguishes saved / derived / unreadable.
- Live actions require a *saved*, active record; derived-only, unreadable,
  missing, expired, paused or revoked all resolve to shadow.
- The read state is recorded on the run record.
- Revocation stops the merge path and the conflict path (same consent).
- The kill switch stops every censused crew path (docs/merge-path-census.md).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.activity import ActivityEntry
from minions.approval.store import DecisionStore
from minions.autonomy.conflicts import handle_conflicts
from minions.autonomy.review import shadow_pass
from minions.crews.engineer_runs_store import (
    EngineerRunRecord,
    EngineerRunStore,
    PRReviewerAssignment,
)
from minions.github.models import PullRequest
from minions.models.manifest import load_active_manifests
from minions.scheduled.pr_review_loop import run_pr_review_loop, sweep_dossier_prs
from minions.settings.derive import (
    ConsentRead,
    effective_posture,
    load_settings,
    settings_consent,
)
from minions.settings.model import Consent, Permissions, ProjectSettings
from minions.settings.store import SettingsStore
from tests.test_autonomy_gates import SRC, TEST
from tests.test_autonomy_watch import _CGH, _conflicts
from tests.test_dossier_pr import World
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _FakeGH, _run_record, _save_record
from tests.test_pr_review_loop import _saved_settings as _review_saved_settings

FOUNDER = "11111111-1111-1111-1111-111111111111"
NOW = datetime.now(tz=UTC)
CREW = ProjectSettings(
    permissions=Permissions(
        merge="crew_low_medium", consent=Consent.granted(NOW - timedelta(days=1))
    )
)


def _manifest(**over: Any) -> Any:
    m = next(iter(load_active_manifests(PROJECTS_DIR).values()))
    return m.model_copy(update=over)


class Broken:
    def get(self, *_a: Any) -> Any:
        raise RuntimeError("store down")


# ---- the interface: saved / derived / unreadable are distinct -----------------


def test_load_settings_reports_three_distinct_sources(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    m = _manifest(tenant_id="t1")
    assert load_settings(store, "t1", m, NOW).source == "derived"
    store.save("t1", m.name, CREW, by="owner", expected_version=0)
    assert load_settings(store, "t1", m, NOW).source == "saved"
    broken = load_settings(Broken(), "t1", m, NOW)  # type: ignore[arg-type]
    assert broken.source == "unreadable"
    assert broken.read_error is not None and "store down" in broken.read_error


def test_unreadable_is_reported_as_unreadable_not_derived(tmp_path: Path) -> None:
    # A founder manifest derives *active* consent; an unreadable store must
    # never report that fallback state as the read state.
    m = _manifest(tenant_id=None)
    read = settings_consent(Broken(), FOUNDER, m, NOW)  # type: ignore[arg-type]
    assert (read.state, read.source) == ("unreadable", "unreadable")
    assert read.live is False and read.gate_state == "unreadable"
    assert read.record_state == "unreadable:unreadable"


def test_derived_founder_consent_is_not_live() -> None:
    m = _manifest(tenant_id=None)
    read = settings_consent(None, None, m, NOW)
    assert (read.state, read.source, read.live) == ("active", "derived", False)
    assert read.gate_state == "derived"


def test_saved_active_is_the_only_live_read(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    m = _manifest(tenant_id="t1")
    store.save("t1", m.name, CREW, by="owner", expected_version=0)
    read = settings_consent(store, "t1", m, NOW)
    assert read.live is True and read.gate_state == "active"
    for settings, state in (
        (ProjectSettings(), "none"),
        (
            ProjectSettings(
                permissions=Permissions(
                    merge="crew_low_medium",
                    consent=Consent(
                        consented_at=NOW - timedelta(days=40),
                        expires_at=NOW - timedelta(days=10),
                    ),
                )
            ),
            "expired",
        ),
        (
            ProjectSettings(
                permissions=Permissions(
                    merge="crew_low_medium",
                    consent=Consent.granted(NOW).model_copy(update={"paused": True}),
                )
            ),
            "paused",
        ),
    ):
        store2 = SettingsStore(tmp_path / f"s-{state}.json")
        store2.save("t1", m.name, settings, by="owner", expected_version=0)
        read = settings_consent(store2, "t1", m, NOW)
        assert (read.state, read.source, read.live) == (state, "saved", False), state


def test_effective_posture_matrix() -> None:
    saved_active = ConsentRead("active", "saved")
    assert effective_posture(mode="on", read=saved_active, frozen=False) == "live"
    for read in (
        ConsentRead("active", "derived"),
        ConsentRead("unreadable", "unreadable"),
        ConsentRead("none", "saved"),
        ConsentRead("expired", "saved"),
        ConsentRead("paused", "saved"),
    ):
        assert effective_posture(mode="on", read=read, frozen=False) == "shadow", read
    assert effective_posture(mode="off", read=saved_active, frozen=False) == "shadow"
    assert effective_posture(mode="shadow", read=saved_active, frozen=False) == "shadow"
    assert effective_posture(mode="on", read=saved_active, frozen=True) == "shadow"
    assert effective_posture(mode="on", read=saved_active, frozen=None) == "shadow"


# ---- the autonomy pass: posture resolution through the interface --------------


def _pass(
    mode: str, read: ConsentRead
) -> tuple[Any, list[ActivityEntry], EngineerRunRecord, list[str]]:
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
    calls: list[str] = []

    def act(_rec: Any, _pr: Any, _verdict: Any, _files: Any) -> str:
        calls.append("merge")
        return "merged"

    report = shadow_pass(
        tenant_id="t1", records=[rec], open_github=lambda _p: GH(),
        planner_risk=lambda _d: "low", save=lambda _r: None,
        record_activity=events.append, mode=mode, budget_ok=lambda _p: True,
        consent=lambda _p: read, notifier_verified=lambda _p: True,
        notify_failed=lambda _p: False, merges_today=lambda _p: 0,
        planned_files=lambda _r: ["src/app.py"], act=act,
    )  # fmt: skip
    return report, events, rec, calls


def test_saved_active_merges_in_live_mode() -> None:
    report, _, rec, calls = _pass("on", ConsentRead("active", "saved"))
    assert calls == ["merge"] and report.merged == 1
    assert rec.consent_read_state == "saved:active"


@pytest.mark.parametrize(
    "read",
    [
        ConsentRead("active", "derived"),
        ConsentRead("unreadable", "unreadable", "RuntimeError: store down"),
        ConsentRead("none", "saved"),
        ConsentRead("expired", "saved"),
        ConsentRead("paused", "saved"),
    ],
)
def test_non_saved_or_inactive_reads_never_merge_in_live_mode(read: ConsentRead) -> None:
    report, events, rec, calls = _pass("on", read)
    assert calls == [] and report.merged == 0 and report.left_for_owner == 1
    assert rec.consent_read_state == read.record_state
    gates = {g["gate"]: g for g in (events[0].extra or {})["gates"]}
    assert gates["autonomy"]["passed"] is False
    assert read.gate_state in gates["autonomy"]["detail"]


def test_unreadable_store_takes_no_live_action_and_is_named_unreadable() -> None:
    report, events, rec, calls = _pass(
        "on", ConsentRead("unreadable", "unreadable", "RuntimeError: store down")
    )
    assert calls == [] and report.left_for_owner == 1
    assert rec.consent_read_state == "unreadable:unreadable"
    gates = {g["gate"]: g for g in (events[0].extra or {})["gates"]}
    assert "unreadable" in gates["autonomy"]["detail"]
    assert "derived" not in gates["autonomy"]["detail"]


def test_derived_active_still_computes_shadow_verdicts() -> None:
    report, _, _, calls = _pass("shadow", ConsentRead("active", "derived"))
    assert calls == [] and report.would_merge == 1


def test_kill_switch_stops_the_autonomy_merge_path() -> None:
    report, _, _, calls = _pass("off", ConsentRead("active", "saved"))
    assert calls == [] and report.merged == 0


# ---- the same consent governs handle_conflicts ---------------------------------


def _conflict_read(read: ConsentRead) -> Any:
    return lambda _p: read


def test_conflicts_resolve_only_on_saved_active() -> None:
    rec = EngineerRunRecord(
        decision_id="d1", project="demo", tenant_id="t1", completed_at=NOW,
        pr_number=7, pr_url="https://example.test/pr/7", branch_name="br", pr_state="open",
    )  # fmt: skip
    r = _conflicts(_CGH(), rec, consent=_conflict_read(ConsentRead("active", "saved")))
    assert r["queued"] == ["d1"] and r["counts"]["resolve_attempted"] == 1
    assert r["counts"]["resolve"] == 0  # queueing never records the result
    assert rec.consent_read_state == "saved:active"


@pytest.mark.parametrize(
    "read",
    [
        ConsentRead("paused", "saved"),  # revoked / paused after being live
        ConsentRead("none", "saved"),  # revoked outright
        ConsentRead("active", "derived"),
        ConsentRead("unreadable", "unreadable", "RuntimeError: store down"),
    ],
)
def test_revocation_and_bad_reads_stop_the_conflict_path(read: ConsentRead) -> None:
    rec = EngineerRunRecord(
        decision_id="d1", project="demo", tenant_id="t1", completed_at=NOW,
        pr_number=7, pr_url="https://example.test/pr/7", branch_name="br", pr_state="open",
    )  # fmt: skip
    r = _conflicts(_CGH(), rec, consent=_conflict_read(read))
    assert r["queued"] == [] and r["counts"]["resolve"] == 0
    assert r["counts"]["left_for_owner"] == 1
    assert rec.consent_read_state == read.record_state


def test_kill_switch_stops_the_conflict_path() -> None:
    rec = EngineerRunRecord(
        decision_id="d1", project="demo", tenant_id="t1", completed_at=NOW,
        pr_number=7, pr_url="https://example.test/pr/7", branch_name="br", pr_state="open",
    )  # fmt: skip
    r = _conflicts(_CGH(), rec, mode="off", consent=_conflict_read(ConsentRead("active", "saved")))
    assert r["queued"] == [] and r["counts"]["left_for_owner"] == 1


def test_handle_conflicts_signature_takes_consent_reads() -> None:
    # The shared-consent contract: handle_conflicts consumes the same
    # ConsentRead the merge path does (exercised above); a bare string
    # still works for older callers.
    rec = EngineerRunRecord(
        decision_id="d1", project="demo", tenant_id="t1", completed_at=NOW,
        pr_number=7, pr_url="https://example.test/pr/7", branch_name="br", pr_state="open",
    )  # fmt: skip
    counts = handle_conflicts(
        tenant_id="t1", records=[rec], open_github=lambda _p: _CGH(), mode="on",
        planner_risk=lambda _d: "low", consent=lambda _p: "active",
        frozen=lambda _p: False, planned_files=lambda _r: ["src/app.py"],
        operator_commits=lambda _g, _b: False, queue_resolution=lambda _r, _k: None,
        save=lambda _r: None, record_activity=lambda _e: None,
        notify=lambda _s, _b: None, set_notify_failed=lambda _f: None,
    )  # fmt: skip
    assert counts["resolve_attempted"] == 1 and counts["resolve"] == 0


# ---- the review-loop merge (census finding a): kill switch + SHA pin ----------


class _PinGH(_FakeGH):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.merge_shas: list[Any] = []

    def get_pull_request(self, number: int) -> PullRequest:
        pr = super().get_pull_request(number)
        return pr.model_copy(update={"head_sha": "deadbeef"})

    def merge_pull_request(self, *, number: int, **kw: Any) -> bool:
        self.merge_shas.append(kw.get("sha"))
        return super().merge_pull_request(number=number, **kw)


def _review_loop(tmp_path: Path, monkeypatch: Any, gh: Any, settings_store: Any) -> Any:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    decision = _decision()
    decisions.save(decision)
    _save_record(runs, _run_record(str(decision.id), pr_number=21))
    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
        open_github_client=lambda _m: gh, settings_store=settings_store,
    )  # fmt: skip
    after = runs.get(str(decision.id))
    assert after is not None
    return report, after


def test_review_loop_merges_pinned_to_the_reviewed_sha(tmp_path: Path, monkeypatch: Any) -> None:
    gh = _PinGH({21: ("success", None)})
    report, rec = _review_loop(
        tmp_path, monkeypatch, gh, _review_saved_settings(tmp_path, monkeypatch)
    )
    assert report.merged == 1 and gh.merge_calls == [21]
    assert gh.merge_shas == ["deadbeef"]
    assert rec.consent_read_state == "saved:active"


def test_review_loop_kill_switch_stops_the_merge(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("MINIONS_AUTONOMY", "off")
    gh = _PinGH({21: ("success", None)})
    report, rec = _review_loop(
        tmp_path, monkeypatch, gh, _review_saved_settings(tmp_path, monkeypatch)
    )
    assert report.merged == 0 and gh.merge_calls == []
    assert rec.owner_must_merge and rec.merge_refused_by == "autonomy.kill_switch"
    assert "kill switch" in (rec.merge_blocked_reason or "")


def test_review_loop_unreadable_store_stops_the_merge(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    gh = _PinGH({21: ("success", None)})
    _, rec = _review_loop(tmp_path, monkeypatch, gh, Broken())
    assert gh.merge_calls == []
    assert rec.consent_read_state == "unreadable:unreadable"
    assert "could not be read" in (rec.merge_blocked_reason or "")


def test_review_loop_revoked_consent_stops_the_merge(tmp_path: Path, monkeypatch: Any) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    paused = ProjectSettings(
        permissions=Permissions(
            merge="crew_low_medium",
            consent=Consent.granted(NOW).model_copy(update={"paused": True}),
        )
    )
    store.save(FOUNDER, "Demo", paused, by="owner", expected_version=0)
    gh = _PinGH({21: ("success", None)})
    _, rec = _review_loop(tmp_path, monkeypatch, gh, store)
    assert gh.merge_calls == []
    assert rec.consent_read_state == "saved:paused"


# ---- the dossier merge (census: owner-approved — kill + freeze, no consent) ---


def test_dossier_merge_is_stopped_by_the_kill_switch_not_consent(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from minions.models.decision import DecisionStatus

    world = World(tmp_path)
    _, decision = world.open()
    world.decide(decision, DecisionStatus.APPROVED)
    outcomes = sweep_dossier_prs(
        world.decisions.list_all(),
        open_github=lambda _p: world.gh,
        decision_store=world.decisions,
        dossier_store=world.dossiers,
        notifier=world.notifier,
        frozen=lambda _p: False,
        kill_switch_off=True,
        now=NOW,
    )
    assert world.gh.merged == []
    assert outcomes[0].action == "waiting" and "kill switch" in (outcomes[0].reason or "")

    # The fleet switch does the same when the caller does not pass it.
    monkeypatch.setenv("MINIONS_AUTONOMY", "off")
    outcomes = world.sweep()
    assert world.gh.merged == [] and outcomes[0].action == "waiting"

    # With the switch not off, the owner-approved merge proceeds — crew
    # consent is not consulted on this path at all.
    monkeypatch.delenv("MINIONS_AUTONOMY")
    outcomes = world.sweep()
    assert outcomes[0].action == "merged" and len(world.gh.merged) == 1
