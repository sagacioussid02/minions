"""beta-startup-lifecycle task 3: one action-aware authorization (S-2).

Each test names the spec scenario it covers
(openspec/changes/beta-startup-lifecycle/specs/startup-lifecycle/spec.md).
"""

from __future__ import annotations

from typing import Any, get_args

import pytest

from minions.startup.authorize import (
    ALPHA_ONLY,
    CADENCE,
    Action,
    Allow,
    AlphaOrderReceipt,
    AuthContext,
    Hold,
    Legacy,
    StartupFacts,
    authorize,
)
from minions.startup.model import StartupRecord

T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
ALPHA_OP = "a1a1a1a1-0000-4000-8000-000000000001"
ALL_ACTIONS: tuple[str, ...] = get_args(Action)


def facts(phase: str = "beta", status: str = "running", **kw: Any) -> StartupFacts:
    gen = kw.pop("generation", 2)
    rec = StartupRecord(tenant_id=T, project_id=P, generation=gen, phase=phase, status=status)  # type: ignore[arg-type]
    base: dict[str, Any] = {
        "startup_mode": "beta",
        "current_generation": gen,
        "record": rec,
        "alpha_operation_id": ALPHA_OP if phase in ("alpha", "done") else None,
    }
    base.update(kw)
    return StartupFacts(**base)


def ctx(**kw: Any) -> AuthContext:
    kw.setdefault("generation", 2)
    return AuthContext(**kw)


def receipt(**kw: Any) -> AlphaOrderReceipt:
    base: dict[str, Any] = {"generation": 2, "operation_id": ALPHA_OP, "order_id": "o1"}
    base.update(kw)
    return AlphaOrderReceipt(**base)


# ---- Legacy ------------------------------------------------------------------


def test_legacy_project_runs_as_before() -> None:
    """Scenario: Legacy project."""
    legacy = StartupFacts(startup_mode="legacy", current_generation=1, record=None)
    for action in ("weekly_planning", "scrum", "execute_approved", "merge_mutation", "initiative"):
        assert authorize(action, AuthContext(), legacy) == Legacy()  # type: ignore[arg-type]
    assert isinstance(authorize("alpha_merge", AuthContext(), legacy), Hold)


# ---- Missing or unreadable state is never Legacy -----------------------------


@pytest.mark.parametrize(
    "bad",
    [
        StartupFacts(startup_mode=None, current_generation=1, record=None),
        StartupFacts(startup_mode="beta", current_generation=None, record=None),
        StartupFacts(startup_mode="beta", current_generation=2, record=None),
        StartupFacts(startup_mode="legacy", current_generation=1, record=None, read_failed=True),
        StartupFacts(startup_mode="enrolled", current_generation=1, record=None),
    ],
)
def test_missing_startup_row_or_failed_read_holds_visibly(bad: StartupFacts) -> None:
    """Scenario: Missing startup row."""
    for action in ALL_ACTIONS:
        got = authorize(action, ctx(), bad)  # type: ignore[arg-type]
        assert isinstance(got, Hold) and got.reason


# ---- Generation ----------------------------------------------------------------


@pytest.mark.parametrize("generation", [None, 1, 3])
def test_wrong_or_missing_generation_is_held(generation: int | None) -> None:
    """Scenario: Wrong or missing generation."""
    f = facts(phase="done", status="verified")
    for action in ("weekly_planning", "merge_mutation", "safety_observation"):
        got = authorize(action, AuthContext(generation=generation), f)  # type: ignore[arg-type]
        assert isinstance(got, Hold)


def test_superseded_generation_and_done_current_allows_ordinary_work() -> None:
    """Scenario: Superseded generation (the current generation is done)."""
    f = facts(phase="done", status="verified", generation=2)
    for action in CADENCE | {"execute_approved", "merge_mutation"}:
        assert isinstance(authorize(action, ctx(), f), Allow)  # type: ignore[arg-type]


def test_a_superseded_record_never_gates_as_current() -> None:
    f = facts(phase="done", status="superseded")
    assert isinstance(authorize("weekly_planning", ctx(), f), Hold)


# ---- Beta ------------------------------------------------------------------------


def test_scrum_and_planning_wait_during_beta() -> None:
    """Scenario: Scrum before discovery."""
    f = facts(phase="beta", status="running")
    for action in CADENCE | {"execute_approved", "merge_mutation"}:
        got = authorize(action, ctx(), f)  # type: ignore[arg-type]
        assert isinstance(got, Hold), action
    assert isinstance(authorize("dossier_analysis", ctx(), f), Allow)


def test_initiative_and_an_approved_decision_wait_during_beta() -> None:
    """Scenario: Initiative and an approved decision during Beta."""
    f = facts(phase="beta", status="running")
    assert isinstance(authorize("initiative", ctx(), f), Hold)
    assert isinstance(authorize("execute_approved", ctx(), f), Hold)
    sibling = StartupFacts(startup_mode="legacy", current_generation=1, record=None)
    assert authorize("initiative", ctx(), sibling) == Legacy()
    assert authorize("execute_approved", ctx(), sibling) == Legacy()


def test_sentry_observes_during_beta_and_its_remediation_waits() -> None:
    """Scenario: Sentry finds a problem during Beta."""
    f = facts(phase="beta", status="running")
    assert isinstance(authorize("safety_observation", ctx(), f), Allow)
    held = authorize("remediation", ctx(), f)
    assert isinstance(held, Hold) and "remediation" in held.reason.lower()


def test_publication_needs_its_own_intent() -> None:
    f = facts(phase="beta", status="verified")
    assert isinstance(authorize("dossier_publication", ctx(), f), Hold)
    assert isinstance(authorize("dossier_publication", ctx(publish_intent=True), f), Allow)


def test_a_finished_beta_does_not_rerun_discovery() -> None:
    for status in ("verified", "partial", "blocked", "failed"):
        f = facts(phase="beta", status=status)
        assert isinstance(authorize("dossier_analysis", ctx(), f), Hold)


def test_a_phase_label_must_match_the_record() -> None:
    f = facts(phase="alpha", status="running")
    got = authorize("alpha_direction", ctx(phase="beta", operation_id=ALPHA_OP), f)
    assert isinstance(got, Hold)


# ---- Alpha -------------------------------------------------------------------------


def test_alpha_owned_work_runs_under_its_receipt_while_planning_waits() -> None:
    """Scenario: Alpha-owned work."""
    f = facts(phase="alpha", status="running")
    for action in ("alpha_order_dispatch", "alpha_review", "alpha_merge", "merge_mutation"):
        assert isinstance(authorize(action, ctx(alpha_receipt=receipt()), f), Allow), action  # type: ignore[arg-type]
    assert isinstance(authorize("alpha_direction", ctx(operation_id=ALPHA_OP), f), Allow)
    assert isinstance(authorize("weekly_planning", ctx(alpha_receipt=receipt()), f), Hold)


def test_alpha_work_without_or_with_a_wrong_receipt_is_held() -> None:
    f = facts(phase="alpha", status="running")
    assert isinstance(authorize("alpha_merge", ctx(), f), Hold)
    assert isinstance(authorize("alpha_merge", ctx(alpha_receipt=receipt(generation=1)), f), Hold)
    wrong_op = receipt(operation_id="b2b2b2b2-0000-4000-8000-000000000002")
    assert isinstance(authorize("alpha_merge", ctx(alpha_receipt=wrong_op), f), Hold)
    assert isinstance(authorize("alpha_direction", ctx(operation_id="other"), f), Hold)


def test_an_ordinary_approval_is_held_during_alpha() -> None:
    """Scenario: Ordinary approval during Alpha."""
    f = facts(phase="alpha", status="running")
    got = authorize("execute_approved", ctx(), f)
    assert isinstance(got, Hold) and "ordinary approval" in got.reason


def test_a_fake_consumer_receipt_is_rejected_in_real_enrollment() -> None:
    """Scenario: Fake consumer in real enrollment."""
    real = facts(phase="alpha", status="running")
    fake = receipt(fake=True)
    got = authorize("alpha_close", ctx(alpha_receipt=fake), real)
    assert isinstance(got, Hold) and "real enrollment" in got.reason
    test = facts(phase="alpha", status="running", test_enrollment=True)
    assert isinstance(authorize("alpha_close", ctx(alpha_receipt=fake), test), Allow)


def test_alpha_partial_close_allows_a_sprint_zero_draft_only() -> None:
    """Scenario: Alpha closes partial."""
    for disposition in ("owner_held", "partial"):
        f = facts(phase="alpha", status="running", alpha_close=disposition)
        assert isinstance(authorize("sprint_zero_draft", ctx(), f), Allow)
        assert isinstance(authorize("weekly_planning", ctx(), f), Hold)
        assert isinstance(authorize("execute_approved", ctx(), f), Hold)
    blocked = facts(phase="alpha", status="running", alpha_close="blocked")
    assert isinstance(authorize("sprint_zero_draft", ctx(), blocked), Hold)


def test_acknowledgement_alone_keeps_ordinary_work_held() -> None:
    """Scenario: Acknowledgement is not completion."""
    f = facts(phase="alpha", status="running", alpha_close=None)
    for action in CADENCE:
        assert isinstance(authorize(action, ctx(), f), Hold)  # type: ignore[arg-type]


# ---- Done and observation ----------------------------------------------------------


def test_done_closes_alpha_only_work() -> None:
    f = facts(phase="done", status="verified")
    for action in ALPHA_ONLY:
        assert isinstance(authorize(action, ctx(alpha_receipt=receipt()), f), Hold)  # type: ignore[arg-type]


def test_observation_always_runs_for_the_current_generation() -> None:
    for phase in ("beta", "alpha", "done"):
        f = facts(phase=phase, status="running")
        for action in ("safety_observation", "merge_observation"):
            assert isinstance(authorize(action, ctx(), f), Allow)  # type: ignore[arg-type]


def test_every_action_gets_an_answer_in_every_phase() -> None:
    """No action falls through: every (phase, action) is decided."""
    for phase in ("beta", "alpha", "done"):
        f = facts(phase=phase, status="running")
        for action in ALL_ACTIONS:
            got = authorize(action, ctx(), f)  # type: ignore[arg-type]
            assert isinstance(got, Allow | Hold)
            if isinstance(got, Hold):
                assert got.reason


# ---- Reading the facts ---------------------------------------------------------


class _Cur:
    def __init__(self, rows: list[Any], fail: bool = False) -> None:
        self.rows, self.fail = list(rows), fail

    def execute(self, _sql: str, _params: tuple[Any, ...]) -> None:
        if self.fail:
            raise RuntimeError("connection reset")

    def fetchone(self) -> Any:
        return self.rows.pop(0) if self.rows else None


def test_loading_facts_never_reads_a_failure_as_legacy() -> None:
    from minions.startup.authorize import load_startup_facts

    failed = load_startup_facts(_Cur([], fail=True), T, P)
    assert failed.read_failed and isinstance(authorize("scrum", ctx(), failed), Hold)
    missing = load_startup_facts(_Cur([None]), T, P)
    assert isinstance(authorize("scrum", ctx(), missing), Hold)
    legacy = load_startup_facts(_Cur([("legacy", 1)]), T, P)
    assert authorize("scrum", ctx(), legacy) == Legacy()


def test_loading_facts_for_an_enrolled_project_on_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    db = os.environ.get("MINIONS_TEST_DATABASE_URL")
    if not db:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.startup.authorize import load_startup_facts
    from minions.startup.store_postgres import PostgresStartupStore
    from tests.test_startup_records import _bootstrap_postgres

    monkeypatch.setenv("MINIONS_DATABASE_URL", db)
    with psycopg.connect(db, autocommit=True) as conn:
        _bootstrap_postgres(conn)
        conn.execute(
            "UPDATE tenant_projects SET startup_mode = 'beta', current_generation = 1 "
            "WHERE project_id = %s",
            (P,),
        )
    store = PostgresStartupStore()
    with psycopg.connect(db) as conn, conn.cursor() as cur:
        # Enrolled, but no record yet: held, not legacy.
        assert isinstance(
            authorize("scrum", ctx(generation=1), load_startup_facts(cur, T, P)), Hold
        )
    store.ensure_record(T, P, 1)
    store.open_operation(T, P, 1, "beta")
    with psycopg.connect(db) as conn, conn.cursor() as cur:
        f = load_startup_facts(cur, T, P)
    assert f.record is not None and f.record.status == "queued"
    assert isinstance(authorize("dossier_analysis", ctx(generation=1), f), Allow)
    assert isinstance(authorize("weekly_planning", ctx(generation=1), f), Hold)
