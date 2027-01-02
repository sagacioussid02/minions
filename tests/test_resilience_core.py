"""Team resilience Stage 1 core: the Jan 2 replay and its counterexamples.

The fixture is an anonymized reconstruction of the Jan 2 HQ QA findings
(openspec team-resilience D7). No tenant identifiers, no I/O, no LLM.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from minions.resilience import (
    Attempt,
    CheckFact,
    ClaimFact,
    FailureEvidence,
    OwnerInput,
    PrFact,
    ProgressState,
    ProjectPicture,
    ReadOutcome,
    Scope,
    classify_progress,
    coalesce,
    detect_all,
    failure_id,
    render_picture,
)

NOW = datetime(2027, 1, 2, 7, 0, tzinfo=UTC)
T = "tenant-a"


def _picture(project: str = "p1", **kw: object) -> ProjectPicture:
    base = ProjectPicture(
        scope=Scope(T, project, "repo-1"),
        read_at=NOW,
        generation="g1",
        default_branch="main",
        head_sha="h" * 40,
        head_checks=(),
        head_checks_read=ReadOutcome.COMPLETE,
        open_prs=(),
        prs_read=ReadOutcome.COMPLETE,
        attempts=(),
        attempts_read=ReadOutcome.COMPLETE,
        delivery_read=ReadOutcome.COMPLETE,
        last_crew_merge_at=NOW - timedelta(hours=1),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def _dep() -> FailureEvidence:
    return FailureEvidence(
        kind="dependency",
        source="preflight",
        package="eslint",
        ranges=("^8.0.0", "^9.0.0"),
        platform="node20",
        raw="npm ERR! ERESOLVE unable to resolve dependency tree ... 12.3s",
    )


def _test(test_ids: tuple[str, ...], raw: str = "") -> FailureEvidence:
    return FailureEvidence(
        kind="test", source="ci", workflow="ci.yml", check="Node tests", test_ids=test_ids, raw=raw
    )


def _fail(i: int, item: str, ev: FailureEvidence, hours_ago: float = 1.0) -> Attempt:
    return Attempt(
        attempt_id=f"a{i}",
        item=item,
        repo_id="repo-1",
        source="preflight",
        at=NOW - timedelta(hours=hours_ago),
        outcome="failed",
        failure=failure_id(ev),
    )


def _concerns(p: ProjectPicture) -> list:  # type: ignore[type-arg]
    return coalesce(detect_all(p, NOW))


# ---- identity ----------------------------------------------------------------


def test_identity_ignores_raw_output_and_timing() -> None:
    a = failure_id(_dep())
    b = failure_id(replace(_dep(), raw="different raw text 99.9s"))
    assert a.key == b.key and a.known


def test_distinct_dependency_conflict_vs_missing_fixture() -> None:
    dep = failure_id(_dep())
    fixture = failure_id(
        FailureEvidence(
            kind="job", source="preflight", failure_kind="missing_fixture", step="install"
        )
    )
    assert dep.key != fixture.key


def test_distinct_parameterized_tests_stay_distinct() -> None:
    a = failure_id(_test(("t.py::test_choice[alpha - beta]",)))
    b = failure_id(_test(("t.py::test_choice[alpha - gamma]",)))
    assert a.key != b.key


def test_no_structured_cause_is_unknown() -> None:
    fid = failure_id(FailureEvidence(kind="none", source="preflight", step="install", raw="boom"))
    assert not fid.known


# ---- the Jan 2 replay (F1-F10) -------------------------------------------------


def test_f1_install_clash_is_one_concern_with_two_detectors() -> None:
    p = _picture(
        attempts=tuple(_fail(i, "order-1", _dep(), hours_ago=i) for i in range(1, 5)),
        approved_deliverable_due=True,
        due_items=("order-1",),
        last_crew_merge_at=NOW - timedelta(days=5),
    )
    concerns = _concerns(p)
    assert len(concerns) == 1
    assert concerns[0].detectors == ("no_progress", "same_failure")


def test_f2_main_failure_shared_by_two_prs() -> None:
    ev = _test(("tests/a.test.js::x",))
    fid = failure_id(ev)
    head = CheckFact("h" * 40, "ci.yml", "Node tests", "failure", fid, run_id="r-main")
    prs = tuple(
        PrFact(
            n,
            "repo-1",
            f"s{n}",
            "b",
            True,
            ("f.py",),
            (replace(head, sha=f"s{n}", run_id=f"r{n}"),),
            order_id=f"o{n}",
            checks_read=ReadOutcome.COMPLETE,
        )
        for n in (62, 64)
    )
    concerns = _concerns(_picture(head_checks=(head,), open_prs=prs))
    assert len(concerns) == 1
    obs = concerns[0].observations[0]
    assert obs.detector == "correlated_failure" and obs.label == "shared_on_default_head"


def test_f2_stale_or_different_workflow_asserts_no_main() -> None:
    ev = _test(("tests/a.test.js::x",))
    fid = failure_id(ev)
    other = CheckFact("h" * 40, "other.yml", "Node tests", "failure", fid, run_id="r-main")
    prs = tuple(
        PrFact(
            n,
            "repo-1",
            f"s{n}",
            "b",
            True,
            (f"f{n}.py",),
            (CheckFact(f"s{n}", "ci.yml", "Node tests", "failure", fid, run_id=f"r{n}"),),
            checks_read=ReadOutcome.COMPLETE,
        )
        for n in (1, 2)
    )
    concerns = _concerns(_picture(head_checks=(other,), open_prs=prs))
    assert concerns[0].observations[0].label == "hypothesis"


def test_f3_no_ci_is_not_passing_and_stalls() -> None:
    p = _picture(
        head_checks_read=ReadOutcome.NOT_CONFIGURED,
        approved_deliverable_due=True,
        due_items=("order-1",),
        last_crew_merge_at=NOW - timedelta(days=5),
    )
    assert "not known to pass" in render_picture(p, now=NOW)
    concerns = _concerns(p)
    assert [c.observations[0].label for c in concerns] == ["crew_failure"]


def test_f4_claim_vs_diff() -> None:
    p = _picture(
        claims=(ClaimFact("c1", "pr:repo-1#40", "pr_claims", False, "claims a CI workflow"),)
    )
    assert [c.detectors for c in _concerns(p)] == [("said_vs_did",)]


def test_f5_unmatched_owner_answer() -> None:
    p = _picture(
        owner_inputs=(
            OwnerInput("q1", "pr:repo-1#43", NOW - timedelta(days=4), "answer", False, False),
        )
    )
    concerns = _concerns(p)
    assert concerns[0].observations[0].label == "unmatched"


def test_f6_new_tenant_without_a_pr_and_nothing_due_is_not_a_failure() -> None:
    p = _picture(onboarded_at=NOW - timedelta(days=14), last_crew_merge_at=None)
    assert _concerns(p) == []


def test_f6_due_deliverable_is_a_miss_however_new_the_project() -> None:
    due = {"approved_deliverable_due": True, "due_items": ("order-1",), "last_crew_merge_at": None}
    for age in (timedelta(hours=10), timedelta(days=3)):
        got = _concerns(_picture(onboarded_at=NOW - age, **due))
        assert [c.observations[0].label for c in got] == ["crew_failure"]


def test_f7_escalation_without_diagnosis_in_stage_1() -> None:
    p = _picture(
        claims=(
            ClaimFact("e1", "pr:repo-1#120", "escalation", False, "asks owner to read reviews"),
        )
    )
    assert _concerns(p)[0].observations[0].label == "escalation"


def test_f8_duplicate_prs_one_order() -> None:
    prs = tuple(
        PrFact(
            n, "repo-1", f"s{n}", "b", True, ("backend/quantum/gates.py",), (), order_id="order-16"
        )
        for n in (61, 62, 63)
    )
    concerns = _concerns(_picture(open_prs=prs))
    assert concerns[0].observations[0].label == "duplicate_prs"
    assert len(concerns[0].items) == 3


def test_f9_repeating_question_is_one_cause() -> None:
    withdrawn = tuple(
        Attempt(f"w{i}", "question:pr-62", None, "question", NOW - timedelta(hours=i), "withdrawn")
        for i in range(1, 6)
    )
    ev = FailureEvidence(
        kind="job", source="question", failure_kind="fix_cap_reached", step="fix_loop"
    )
    failed = tuple(
        replace(_fail(10 + i, "question:pr-62", ev, hours_ago=i), repo_id=None) for i in range(1, 4)
    )
    concerns = _concerns(_picture(attempts=withdrawn + failed))
    assert len(concerns) == 1
    assert concerns[0].detectors == ("churn", "same_failure")


def test_f10_wrong_count() -> None:
    p = _picture(claims=(ClaimFact("k1", "hq:crew_count", "count", False, "105 vs 46 profiles"),))
    assert _concerns(p)[0].detectors == ("said_vs_did",)


# ---- negatives and boundaries ----------------------------------------------------


def test_one_failure_observed_five_times_is_not_a_repeat() -> None:
    one = _fail(1, "order-1", _dep())
    assert _concerns(_picture(attempts=(one,) * 5)) == []


def test_fallback_identity_never_repeats() -> None:
    ev = FailureEvidence(kind="none", source="preflight", step="install", raw="boom")
    p = _picture(attempts=tuple(_fail(i, "order-1", ev) for i in range(6)))
    assert _concerns(p) == []


def test_owner_pause_suppresses_no_progress_only() -> None:
    p = _picture(
        owner_paused=True,
        approved_deliverable_due=True,
        claims=(ClaimFact("c9", "x", "pr_claims", False),),
    )
    assert [c.detectors for c in _concerns(p)] == [("said_vs_did",)]


def test_waiting_on_owner_is_labelled() -> None:
    state, _ = classify_progress(_picture(proposal_awaiting_owner=True), NOW)
    assert state is ProgressState.WAITING_ON_OWNER


def test_unreadable_inputs_are_unknown_not_healthy() -> None:
    p = _picture(attempts_read=ReadOutcome.UNREADABLE)
    assert _concerns(p)[0].observations[0].label == "unknown"


def test_healthy_project_stays_quiet() -> None:
    assert _concerns(_picture(attempts=(_fail(1, "order-1", _dep()),))) == []


def test_two_causes_stay_two_concerns() -> None:
    prs = tuple(
        PrFact(n, "repo-1", f"s{n}", "b", True, ("a.py",), (), order_id="o") for n in (1, 2)
    )
    p = _picture(attempts=tuple(_fail(i, "order-9", _dep()) for i in range(3)), open_prs=prs)
    assert len(_concerns(p)) == 2


def test_unlinked_failure_and_overdue_deliverable_stay_apart() -> None:
    p = _picture(
        attempts=tuple(_fail(i, "order-9", _dep()) for i in range(3)),
        approved_deliverable_due=True,
        due_items=("order-1",),
    )
    assert len(_concerns(p)) == 2


def test_no_cross_scope_effect() -> None:
    a = _picture("p1", attempts=tuple(_fail(i, "order-1", _dep()) for i in range(2)))
    b = _picture("p2", attempts=tuple(_fail(i + 10, "order-1", _dep()) for i in range(2)))
    obs = detect_all(a, NOW) + detect_all(b, NOW)
    assert obs == []


def test_render_never_claims_unread_health() -> None:
    text = render_picture(_picture(prs_read=ReadOutcome.TRUNCATED), now=NOW)
    assert "not a count of zero" in text
