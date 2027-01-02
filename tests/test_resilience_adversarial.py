"""Team resilience core: adversarial cases from the R1 red-team review.

Four classes: no false health or failure; attempt identity and scope;
correlation without stale or foreign corroboration; concern and renderer
boundaries. Pure, synthetic data only.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from minions.resilience import (
    Attempt,
    CheckFact,
    ClaimFact,
    FailureEvidence,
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
from minions.resilience.concerns import Concern, ConcernKey
from minions.resilience.detectors import Observation, correlated_failure, same_failure

NOW = datetime(2027, 1, 2, 7, 0, tzinfo=UTC)
HEAD = "h" * 40


def _pic(**kw: object) -> ProjectPicture:
    base = ProjectPicture(
        scope=Scope("t", "p", "repo-1"),
        read_at=NOW,
        generation="g1",
        default_branch="main",
        head_sha=HEAD,
        head_checks=(),
        head_checks_read=ReadOutcome.COMPLETE,
        open_prs=(),
        prs_read=ReadOutcome.COMPLETE,
        attempts=(),
        attempts_read=ReadOutcome.COMPLETE,
        delivery_read=ReadOutcome.COMPLETE,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def _dep(platform: str = "node20") -> FailureEvidence:
    return FailureEvidence(
        kind="dependency",
        source="preflight",
        package="eslint",
        ranges=("^8", "^9"),
        platform=platform,
    )


FID = failure_id(_dep())


def _att(i: int, item: str = "order-1", repo: str | None = "repo-1", hours: float = 1.0) -> Attempt:
    return Attempt(f"a{i}", item, repo, "preflight", NOW - timedelta(hours=hours), "failed", FID)


def _chk(sha: str, conclusion: str = "failure", run: str = "r1", name: str = "tests") -> CheckFact:
    return CheckFact(sha, "ci.yml", name, conclusion, FID if conclusion == "failure" else None, run)


def _pr(
    n: int, repo: str = "repo-1", sha: str | None = None, checks: tuple[CheckFact, ...] = ()
) -> PrFact:
    return PrFact(
        n, repo, sha or f"s{n}" * 8, "b", True, ("a.py",), checks, checks_read=ReadOutcome.COMPLETE
    )


DUE = {"approved_deliverable_due": True, "due_items": ("order-1",)}


# ---- 1. no false health or failure ----------------------------------------------


@pytest.mark.parametrize("field", ["prs_read", "attempts_read", "delivery_read"])
@pytest.mark.parametrize(
    "outcome",
    [ReadOutcome.PARTIAL, ReadOutcome.TRUNCATED, ReadOutcome.NOT_CONFIGURED, ReadOutcome.NO_ACCESS],
)
def test_incomplete_read_is_unknown_never_healthy_or_crew_failure(
    field: str, outcome: ReadOutcome
) -> None:
    state, _ = classify_progress(_pic(**{field: outcome, **DUE}), NOW)
    assert state is ProgressState.UNKNOWN


def test_delivery_facts_never_read_prove_nothing() -> None:
    p = replace(_pic(), delivery_read=ReadOutcome.NOT_CONFIGURED)
    assert classify_progress(p, NOW)[0] is ProgressState.UNKNOWN


def test_due_without_items_is_unknown() -> None:
    p = _pic(approved_deliverable_due=True)
    assert classify_progress(p, NOW)[0] is ProgressState.UNKNOWN


@pytest.mark.parametrize("age", [timedelta(hours=3), timedelta(days=3), -timedelta(minutes=5)])
def test_stale_or_future_picture_is_unknown(age: timedelta) -> None:
    p = _pic(read_at=NOW - age, **DUE)
    assert classify_progress(p, NOW)[0] is ProgressState.UNKNOWN


def test_verified_owner_pause_still_shows_when_attempts_unread() -> None:
    p = _pic(owner_paused=True, attempts_read=ReadOutcome.TRUNCATED)
    assert classify_progress(p, NOW)[0] is ProgressState.NON_ACTIONABLE


def test_positive_crew_failure_still_surfaces() -> None:
    assert classify_progress(_pic(**DUE), NOW)[0] is ProgressState.CREW_FAILURE


REQ = (("ci.yml", "tests"),)


@pytest.mark.parametrize(
    ("checks", "required"),
    [
        ((), REQ),  # nothing read
        ((_chk(HEAD, "pending"),), REQ),
        ((_chk(HEAD, "skipped"),), REQ),
        ((_chk("o" * 40, "success"),), REQ),  # success at an old SHA
        ((_chk(HEAD, "success", run=""),), REQ),  # not pinned
        ((_chk(HEAD, "success"),), None),  # required checks unknown
    ],
)
def test_render_never_claims_passing_without_full_pinned_success(
    checks: tuple[CheckFact, ...], required: tuple[tuple[str, str], ...] | None
) -> None:
    text = render_picture(_pic(head_checks=checks, required_checks=required), now=NOW)
    assert "passing" not in text.replace("not known to pass", "")
    assert "not known to pass" in text


def test_render_passing_only_with_every_required_check_at_head() -> None:
    text = render_picture(_pic(head_checks=(_chk(HEAD, "success"),), required_checks=REQ), now=NOW)
    assert "required checks passing" in text


def test_pr_with_unconfigured_checks_read_is_not_passing() -> None:
    pr = replace(_pr(5), checks_read=ReadOutcome.NOT_CONFIGURED)
    text = render_picture(_pic(open_prs=(pr,), required_checks=REQ), now=NOW)
    assert "not known to pass" in text


def test_pr_with_no_checks_is_not_passing() -> None:
    text = render_picture(_pic(open_prs=(_pr(5),), required_checks=REQ), now=NOW)
    assert "repo-1#5" in text and "not known to pass" in text


# ---- 2. attempt identity and scope -------------------------------------------------


def test_two_repos_never_add_up_to_one_repeat() -> None:
    atts = (_att(1), _att(2), _att(3, repo="repo-2"), _att(4, repo="repo-2"))
    assert same_failure(_pic(attempts=atts), NOW) == []


def test_repeats_stay_per_repository() -> None:
    atts = tuple(_att(i) for i in range(3)) + tuple(_att(10 + i, repo="repo-2") for i in range(3))
    obs = same_failure(_pic(attempts=atts), NOW)
    assert sorted(o.repo_id or "" for o in obs) == ["repo-1", "repo-2"]


def test_one_receipt_replayed_across_items_is_dropped() -> None:
    atts = tuple(replace(_att(1), item=f"order-{i}") for i in range(5))
    assert same_failure(_pic(attempts=atts), NOW) == []


def test_future_dated_attempts_do_not_count() -> None:
    atts = tuple(_att(i, hours=-1) for i in range(3))
    assert same_failure(_pic(attempts=atts), NOW) == []


def test_incomplete_attempt_read_counts_nothing() -> None:
    atts = tuple(_att(i) for i in range(5))
    assert same_failure(_pic(attempts=atts, attempts_read=ReadOutcome.TRUNCATED), NOW) == []


@pytest.mark.parametrize(
    "ev",
    [
        FailureEvidence(kind="test", source="ci", workflow="ci.yml", check="t", test_ids=("",)),
        FailureEvidence(kind="test", source="ci", workflow="", check="t", test_ids=("a::b",)),
        FailureEvidence(
            kind="test", source="ci", workflow="ci.yml", check="t", test_ids=("a::b", " ")
        ),
        _dep(platform=""),
        FailureEvidence(kind="diagnostic", source="ci", code="TS2304", subject=" "),
        FailureEvidence(kind="job", source="", failure_kind="x", step="y"),
    ],
)
def test_incomplete_structured_evidence_is_unknown(ev: FailureEvidence) -> None:
    assert not failure_id(ev).known


def test_explicit_any_platform_and_full_parameter_ids() -> None:
    assert failure_id(_dep(platform="*")).known
    a = FailureEvidence(kind="test", source="ci", workflow="w", check="c", test_ids=("t::x[1-2]",))
    b = replace(a, test_ids=("t::x[1-3]",))
    assert failure_id(a).key != failure_id(b).key


# ---- 3. correlation ----------------------------------------------------------------------


def test_check_at_an_old_pr_sha_is_not_current() -> None:
    prs = (_pr(1, checks=(_chk("o" * 40),)), _pr(2, checks=(_chk("o" * 40, run="r2"),)))
    assert correlated_failure(_pic(open_prs=prs), NOW) == []


def test_unpinned_checks_do_not_correlate() -> None:
    prs = tuple(_pr(n) for n in (1, 2))
    prs = tuple(replace(p, checks=(_chk(p.head_sha, run=""),)) for p in prs)
    assert correlated_failure(_pic(open_prs=prs), NOW) == []


def test_default_head_of_another_repo_never_corroborates() -> None:
    pr = _pr(7, repo="repo-2")
    pr = replace(pr, checks=(_chk(pr.head_sha),))
    p = _pic(open_prs=(pr,), head_checks=(_chk(HEAD, run="main"),))
    assert correlated_failure(p, NOW) == []


def test_stale_picture_never_corroborates() -> None:
    pr = _pr(7)
    pr = replace(pr, checks=(_chk(pr.head_sha),))
    p = _pic(open_prs=(pr,), head_checks=(_chk(HEAD, run="main"),), read_at=NOW - timedelta(days=3))
    assert correlated_failure(p, NOW) == []
    assert all(o.detector == "no_progress" for o in detect_all(p, NOW))


def test_corroboration_evidence_names_exact_checks() -> None:
    pr = _pr(7)
    pr = replace(pr, checks=(_chk(pr.head_sha, run="r7"),))
    (o,) = correlated_failure(_pic(open_prs=(pr,), head_checks=(_chk(HEAD, run="main"),)), NOW)
    assert o.label == "shared_on_default_head"
    assert f"check:repo-1#7@{pr.head_sha}:r7" in o.evidence
    assert f"check:repo-1@{HEAD}:main" in o.evidence


# ---- 4. concerns and rendering -------------------------------------------------------------


def _churn(repo: str) -> tuple[Attempt, ...]:
    return tuple(
        Attempt(f"w{repo}{i}", "order-1", repo, "plan", NOW - timedelta(hours=i), "withdrawn")
        for i in range(1, 4)
    )


def test_churn_and_failure_in_different_repos_stay_apart() -> None:
    atts = tuple(_att(i) for i in range(3)) + _churn("repo-2")
    assert len(coalesce(detect_all(_pic(attempts=atts), NOW))) == 2


def test_exact_replay_is_one_observation() -> None:
    obs = same_failure(_pic(attempts=tuple(_att(i) for i in range(3))), NOW)
    (c,) = coalesce(obs + obs)
    assert len(c.observations) == 1


def test_render_distinguishes_same_number_in_two_repos() -> None:
    text = render_picture(_pic(open_prs=(_pr(5), _pr(5, repo="repo-2"))), now=NOW)
    assert "repo-1#5" in text and "repo-2#5" in text


def test_render_refuses_a_foreign_concern() -> None:
    o = Observation("said_vs_did", "other", "p", None, "claim:c", ("x",), ("c",), "count", "r")
    foreign = Concern(ConcernKey("other", "p", None, "claim:c"), (o,))
    with pytest.raises(ValueError):
        render_picture(_pic(), [foreign], now=NOW)


def test_render_hides_private_ids_and_record_text() -> None:
    atts = tuple(_att(i) for i in range(3))
    p = _pic(attempts=atts, claims=(ClaimFact("c1", "x", "count", False, "secret token abc123"),))
    text = render_picture(p, coalesce(detect_all(p, NOW)), now=NOW)
    assert FID.key is not None and FID.key not in text
    assert "secret token" not in text


# ---- r2 residuals: current attempts, PR-local policy, grace, lineage ---------------

from minions.resilience.concerns import ConflictingObservationError  # noqa: E402


def _at(conclusion: str, attempt: int, run: str = "r1", sha: str = HEAD) -> CheckFact:
    return CheckFact(
        sha, "ci.yml", "tests", conclusion, FID if conclusion == "failure" else None, run, attempt
    )


def test_newer_pending_attempt_is_not_passing() -> None:
    p = _pic(head_checks=(_at("success", 1), _at("pending", 2)), required_checks=REQ)
    text = render_picture(p, now=NOW)
    assert "required checks passing" not in text and "not known to pass" in text


def test_passed_rerun_is_not_a_default_head_failure() -> None:
    pr = _pr(7)
    pr = replace(pr, checks=(_chk(pr.head_sha, run="r7"),))
    p = _pic(open_prs=(pr,), head_checks=(_at("failure", 1), _at("success", 2)))
    assert correlated_failure(p, NOW) == []


def test_unordered_attempts_are_ambiguous_not_optimistic() -> None:
    p = _pic(head_checks=(_at("success", 0, "ra"), _at("failure", 0, "rb")), required_checks=REQ)
    text = render_picture(p, now=NOW)
    assert "passing" not in text.replace("not known to pass", "") and "FAILING" not in text
    assert p.head_failure("ci.yml", "tests") is None


def test_pr_never_borrows_the_default_branch_policy() -> None:
    pr = _pr(9, repo="repo-2")
    pr = replace(pr, checks=(_chk(pr.head_sha, "success"),), checks_read=ReadOutcome.COMPLETE)
    text = render_picture(_pic(open_prs=(pr,), required_checks=REQ), now=NOW)
    assert "repo-2#9" in text and "required checks unknown" in text


def test_pr_with_its_own_policy_can_pass_and_partial_read_cannot() -> None:
    pr = _pr(9)
    ok = replace(
        pr,
        checks=(_chk(pr.head_sha, "success"),),
        checks_read=ReadOutcome.COMPLETE,
        required_checks=REQ,
    )
    assert "required checks passing" in render_picture(_pic(open_prs=(ok,)), now=NOW)
    partial = replace(ok, checks_read=ReadOutcome.PARTIAL)
    assert "required checks passing" not in render_picture(_pic(open_prs=(partial,)), now=NOW)


def test_stale_picture_renders_historical_never_passing() -> None:
    p = _pic(
        head_checks=(_chk(HEAD, "success"),), required_checks=REQ, read_at=NOW - timedelta(days=3)
    )
    text = render_picture(p, now=NOW)
    assert "HISTORICAL" in text and "required checks passing" not in text


def test_due_work_is_a_miss_even_for_a_ten_hour_old_project() -> None:
    p = _pic(onboarded_at=NOW - timedelta(hours=10), **DUE)
    assert [o.label for o in detect_all(p, NOW)] == ["crew_failure"]


def _o(
    detector: str, repo: str | None, cause: str, evidence: tuple[str, ...], **kw: object
) -> Observation:
    base: dict[str, object] = {"items": ("order-1",), "label": "repeat", "reason": "r"}
    base.update(kw)
    return Observation(detector, "t", "p", repo, cause, evidence=evidence, **base)  # type: ignore[arg-type]


def test_no_progress_of_another_repo_never_joins_a_failure() -> None:
    fail = _o("same_failure", "repo-1", "failure:k", ("a1", "a2", "a3"))
    np = _o(
        "no_progress", "repo-2", "no_progress:crew_failure", ("picture:g",), label="crew_failure"
    )
    assert len(coalesce([fail, np])) == 2


def test_no_progress_of_the_same_repo_links_on_its_items() -> None:
    fail = _o("same_failure", "repo-1", "failure:k", ("a1", "a2", "a3"))
    np = _o(
        "no_progress", "repo-1", "no_progress:crew_failure", ("picture:g",), label="crew_failure"
    )
    (c,) = coalesce([fail, np])
    assert c.detectors == ("no_progress", "same_failure")


def test_nested_foreign_observation_is_refused() -> None:
    foreign = Observation(
        "said_vs_did", "other", "p", None, "claim:c", ("x",), ("c",), "count", "r"
    )
    with pytest.raises(ValueError):
        Concern(ConcernKey("t", "p", None, "claim:c"), (foreign,))


def test_evidence_order_is_canonical_and_conflicts_refused() -> None:
    a = _o("same_failure", "repo-1", "failure:k", ("a1", "a2", "a3"))
    b = _o("same_failure", "repo-1", "failure:k", ("a3", "a1", "a2"))
    (c,) = coalesce([a, b])
    assert len(c.observations) == 1
    bad = _o("same_failure", "repo-1", "failure:k", ("a1", "a2", "a3"), label="unknown")
    with pytest.raises(ConflictingObservationError):
        coalesce([a, bad])


def test_observation_without_evidence_is_refused() -> None:
    with pytest.raises(ValueError):
        _o("same_failure", "repo-1", "failure:k", ("", " "))


# ---- r3 residuals: current PR evidence, cross-run order, attempt provenance ---------


def test_pr_reruns_that_passed_are_not_current_failures() -> None:
    prs = []
    for n in (1, 2):
        pr = _pr(n)
        prs.append(
            replace(
                pr,
                checks=(
                    _at("failure", 1, f"r{n}", pr.head_sha),
                    _at("success", 2, f"r{n}", pr.head_sha),
                ),
            )
        )
    assert correlated_failure(_pic(open_prs=tuple(prs)), NOW) == []


def test_partial_pr_checks_never_corroborate() -> None:
    pr = _pr(7)
    pr = replace(pr, checks=(_chk(pr.head_sha, run="r7"),), checks_read=ReadOutcome.PARTIAL)
    assert (
        correlated_failure(_pic(open_prs=(pr,), head_checks=(_chk(HEAD, run="main"),)), NOW) == []
    )


def test_attempts_of_different_runs_are_not_ordered() -> None:
    p = _pic(
        head_checks=(_at("success", 5, "run-a"), _at("pending", 1, "run-b")), required_checks=REQ
    )
    text = render_picture(p, now=NOW)
    assert "required checks passing" not in text and "not known to pass" in text


@pytest.mark.parametrize("order", [1, -1])
def test_one_run_attempt_with_two_conclusions_is_ambiguous(order: int) -> None:
    checks = (_at("success", 1), _at("failure", 1))[::order]
    p = _pic(head_checks=checks, required_checks=REQ)
    text = render_picture(p, now=NOW)
    assert "required checks passing" not in text and "FAILING" not in text


@pytest.mark.parametrize("order", [1, -1])
def test_attempt_receipt_with_two_times_is_a_conflict(order: int) -> None:
    fresh = [_att(i) for i in range(3)]
    stale = replace(fresh[0], at=NOW - timedelta(days=3))
    atts = tuple(([stale] + fresh)[::order])
    obs = same_failure(_pic(attempts=atts), NOW)
    assert obs == []  # a0 is conflicted, leaving two: below the threshold either way
