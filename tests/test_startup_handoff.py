"""beta-startup-lifecycle task 6: the Alpha hand-off contract.

Runs against the JSON store, and against Postgres when
``MINIONS_TEST_DATABASE_URL`` points at a scratch database (skipped otherwise).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from minions.startup.authorize import AuthContext, StartupFacts, authorize
from minions.startup.fake_alpha import run_fake_alpha
from minions.startup.handoff import (
    Handoff,
    HandoffRefused,
    alpha_close_for,
    handoff_from_outcome,
    handoff_id,
)
from minions.startup.handoff_store import HandoffStore, HandoffStoreLike
from minions.startup.model import Outcome, StartupRecord
from minions.startup.transitions import BetaResult, beta_transition
from tests.test_startup_records import SIBLING, TEST_DB, P, T, _bootstrap_postgres

MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
SHA = "a" * 40


@pytest.fixture(params=["json", "postgres"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[HandoffStoreLike]:
    if request.param == "json":
        yield HandoffStore(tmp_path / "handoff.json")
        return
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.startup.handoff_store_postgres import PostgresHandoffStore

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS startup_handoff CASCADE")
        _bootstrap_postgres(conn)
        conn.execute((MIGRATIONS / "0066_startup_handoff.sql").read_text())
        conn.execute((MIGRATIONS / "0066_startup_handoff.sql").read_text())  # idempotent
        for p in (P, SIBLING):
            for g in (1, 2):
                conn.execute(
                    "INSERT INTO project_startup (tenant_id, project_id, generation) "
                    "VALUES (%s, %s, %s)",
                    (T, p, g),
                )
    yield PostgresHandoffStore()


def verified(generation: int = 1, project: str = P) -> Handoff:
    t = beta_transition(BetaResult("verified", baseline_ref="b-1", repo_sha=SHA))
    assert t.outcome is not None
    return handoff_from_outcome(
        tenant_id=T, project_id=project, generation=generation, outcome=t.outcome,
        verified_domains=["devops", "code", "code"], owner_revision="o-3",
        settings_revision="s-7",
    )  # fmt: skip


# ---- building the hand-off from the Beta outcome -------------------------------------


def test_each_beta_row_hands_alpha_the_matching_mode() -> None:
    cases = {
        BetaResult("verified", baseline_ref="b", repo_sha=SHA): ("full", SHA, []),
        BetaResult("partial", baseline_ref="b", repo_sha=SHA, gaps=("devops",)): (
            "verify_gaps", SHA, ["devops"],
        ),
        BetaResult("empty_repository", baseline_ref="b"): ("direction_readonly", "empty", []),
    }  # fmt: skip
    for result, (mode, sha, gaps) in cases.items():
        outcome = beta_transition(result).outcome
        assert outcome is not None
        h = handoff_from_outcome(
            tenant_id=T, project_id=P, generation=1, outcome=outcome,
            verified_domains=[], owner_revision=None, settings_revision=None,
        )  # fmt: skip
        assert (h.mode, h.repo_sha, h.gaps) == (mode, sha, gaps)


def test_a_stopped_outcome_hands_nothing_to_alpha() -> None:
    for result in (
        BetaResult("grounding_failure"),
        BetaResult("budget_exhausted"),
        BetaResult("grant_revoked"),
    ):
        outcome = beta_transition(result).outcome
        assert outcome is not None
        with pytest.raises(HandoffRefused):
            handoff_from_outcome(
                tenant_id=T, project_id=P, generation=1, outcome=outcome,
                verified_domains=[], owner_revision=None, settings_revision=None,
            )  # fmt: skip


def test_the_payload_carries_revisions_as_evidence_and_one_id_per_generation() -> None:
    h = verified()
    assert h.verified_domains == ["code", "devops"]
    assert (h.owner_revision, h.settings_revision, h.baseline_ref) == ("o-3", "s-7", "b-1")
    assert h.id == handoff_id(T, P, 1, "alpha.v1") == verified().id
    assert h.correlation_id != verified().correlation_id
    assert verified(generation=2).id != h.id


# ---- the store ----------------------------------------------------------------------


def test_recording_twice_keeps_the_first(store: HandoffStoreLike) -> None:
    first, created = store.record(verified(), now=NOW)
    again, created2 = store.record(verified(), now=NOW)
    assert (created, created2) == (True, False)
    assert again.correlation_id == first.correlation_id
    got = store.get(T, P, 1)
    assert got is not None and got.status == "pending"
    assert store.get(T, P, 2) is None


def test_acknowledgement_is_receipt_not_completion(store: HandoffStoreLike) -> None:
    h, _ = store.record(verified(), now=NOW)
    acked = store.acknowledge(h.id, "alpha", {"order": "o1"}, test_enrollment=False, now=NOW)
    assert acked.status == "acknowledged" and acked.consumer == "alpha"
    assert alpha_close_for(acked, current_generation=1, test_enrollment=False) is None
    # Acknowledging again is a no-op; another consumer is refused.
    assert store.acknowledge(h.id, "alpha", {}, test_enrollment=False, now=NOW).ack_receipt == {
        "order": "o1"
    }
    with pytest.raises(HandoffRefused, match="already acknowledged"):
        store.acknowledge(h.id, "fake", {}, test_enrollment=True, now=NOW)


def test_close_needs_the_acknowledging_consumer_and_the_current_generation(
    store: HandoffStoreLike,
) -> None:
    h, _ = store.record(verified(), now=NOW)
    with pytest.raises(HandoffRefused, match="only after it acknowledged"):
        store.close(h.id, "alpha", "proved", {}, current_generation=1, test_enrollment=False,
                    now=NOW)  # fmt: skip
    store.acknowledge(h.id, "alpha", {}, test_enrollment=False, now=NOW)
    with pytest.raises(HandoffRefused, match="current generation"):
        store.close(h.id, "alpha", "proved", {}, current_generation=2, test_enrollment=False,
                    now=NOW)  # fmt: skip
    closed = store.close(h.id, "alpha", "owner_held", {"q": 1}, current_generation=1,
                         test_enrollment=False, now=NOW)  # fmt: skip
    assert (closed.status, closed.disposition) == ("closed", "owner_held")
    assert alpha_close_for(closed, current_generation=1, test_enrollment=False) == "owner_held"
    # The same close is a no-op; a different one is refused.
    same = store.close(h.id, "alpha", "owner_held", {}, current_generation=1,
                       test_enrollment=False, now=NOW)  # fmt: skip
    assert same.close_receipt == {"q": 1}
    with pytest.raises(HandoffRefused, match="already closed"):
        store.close(h.id, "alpha", "proved", {}, current_generation=1, test_enrollment=False,
                    now=NOW)  # fmt: skip


def test_a_blocked_close_says_why(store: HandoffStoreLike) -> None:
    h, _ = store.record(verified(), now=NOW)
    store.acknowledge(h.id, "alpha", {}, test_enrollment=False, now=NOW)
    with pytest.raises(HandoffRefused, match="says why"):
        store.close(h.id, "alpha", "blocked", {}, current_generation=1, test_enrollment=False,
                    now=NOW)  # fmt: skip
    got = store.close(h.id, "alpha", "blocked", {"reason": "no CI access"}, current_generation=1,
                      test_enrollment=False, now=NOW)  # fmt: skip
    assert got.disposition == "blocked"


def test_an_undelivered_hand_off_is_blocked_with_its_reason_and_never_ready(
    store: HandoffStoreLike,
) -> None:
    h, _ = store.record(verified(), now=NOW)
    with pytest.raises(HandoffRefused):
        store.block(h.id, "  ", now=NOW)
    b = store.block(h.id, "no Alpha consumer is installed", now=NOW)
    assert (b.status, b.blocked_reason) == ("blocked", "no Alpha consumer is installed")
    assert alpha_close_for(b, current_generation=1, test_enrollment=True) is None
    with pytest.raises(HandoffRefused, match="blocked"):
        store.acknowledge(h.id, "alpha", {}, test_enrollment=False, now=NOW)


def test_the_fake_consumer_works_only_in_test_enrollment(store: HandoffStoreLike) -> None:
    h, _ = store.record(verified(), now=NOW)
    with pytest.raises(HandoffRefused, match="test enrollment"):
        run_fake_alpha(store, h, current_generation=1, test_enrollment=False, now=NOW)
    with pytest.raises(HandoffRefused, match="real enrollment"):
        store.acknowledge(h.id, "fake", {}, test_enrollment=False, now=NOW)
    got = store.get(T, P, 1)
    assert got is not None and got.status == "pending"
    done = run_fake_alpha(store, h, current_generation=1, test_enrollment=True, now=NOW)
    assert (done.status, done.consumer, done.disposition) == ("closed", "fake", "proved")
    # Its close counts only in test enrollment.
    assert alpha_close_for(done, current_generation=1, test_enrollment=True) == "proved"
    assert alpha_close_for(done, current_generation=1, test_enrollment=False) is None


def test_two_consumers_racing_to_acknowledge_have_one_winner(store: HandoffStoreLike) -> None:
    h, _ = store.record(verified(), now=NOW)
    wins: list[str] = []
    errors: list[str] = []

    def go(consumer: Any) -> None:
        try:
            got = store.acknowledge(h.id, consumer, {}, test_enrollment=True, now=NOW)
            wins.append(got.consumer or "")
        except HandoffRefused:
            errors.append(consumer)

    threads = [threading.Thread(target=go, args=(c,)) for c in ("alpha", "fake") * 3]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got = store.get(T, P, 1)
    assert got is not None and got.consumer in ("alpha", "fake")
    assert set(wins) == {got.consumer}
    assert len(errors) == 3


# ---- what authorization reads -------------------------------------------------------


def test_sprint_zero_follows_the_alpha_close() -> None:
    record = StartupRecord(tenant_id=T, project_id=P, generation=1, phase="alpha",
                           status="running")  # fmt: skip
    cases = [("owner_held", "allow"), ("partial", "allow"), (None, "hold"), ("blocked", "hold")]
    for close, expected in cases:
        facts = StartupFacts(
            startup_mode="beta",
            current_generation=1,
            record=record,
            alpha_operation_id="op",
            alpha_close=close,  # type: ignore[arg-type]
        )
        assert authorize("sprint_zero_draft", AuthContext(generation=1), facts).kind == expected, (
            close
        )


def test_outcome_without_intent_is_refused() -> None:
    with pytest.raises(HandoffRefused, match="no Alpha intent"):
        handoff_from_outcome(
            tenant_id=T, project_id=P, generation=1,
            outcome=Outcome(status="verified", repo_sha=SHA),
            verified_domains=[], owner_revision=None, settings_revision=None,
        )  # fmt: skip
