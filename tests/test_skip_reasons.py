"""crew-ships-end-to-end D4/D5: stable skip codes + episode accounting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.crews.skip_reasons import (
    classify_engineer_skip,
    close_episode,
    note_attempt,
    note_skip,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
WEEK = timedelta(hours=168)


def _result(**kw: object) -> EngineerResult:
    base: dict[str, object] = {"decision_id": "d1", "skipped": True, "dry_run": False}
    base.update(kw)
    return EngineerResult(**base)  # type: ignore[arg-type]


def _record() -> EngineerRunRecord:
    return EngineerRunRecord(decision_id="d1", project="Demo", completed_at=NOW)


# --------------------------- classification ---------------------------------


def test_classify_prefers_the_engineers_own_tag() -> None:
    r = _result(skip_reason="whatever prose", skip_reason_code="preflight_failed")
    assert classify_engineer_skip(r) == "preflight_failed"


def test_classify_reads_structured_fields() -> None:
    assert classify_engineer_skip(_result(claim_violations=["x"])) == "guardrail_claims"
    assert classify_engineer_skip(_result(api_violations=["x"])) == "guardrail_public_api"
    assert (
        classify_engineer_skip(_result(preflight_attempted=True, preflight_ok=False))
        == "preflight_failed"
    )


def test_classify_matches_known_prose() -> None:
    assert (
        classify_engineer_skip(_result(skip_reason="decision status is executed, must be APPROVED"))
        == "decision_not_approved"
    )
    assert (
        classify_engineer_skip(
            _result(
                skip_reason="branch 'minions/eng/x' already exists; resolve manually before retry"
            )
        )
        == "branch_already_exists"
    )
    assert (
        classify_engineer_skip(_result(skip_reason="held for a human: ambiguous outcome"))
        == "held_for_human"
    )


def test_classify_falls_back_to_a_named_code() -> None:
    r = _result(skip_reason="every proposed file exceeds the grounding limit")
    assert classify_engineer_skip(r) == "engineer_skipped"


# --------------------------- episode accounting ------------------------------


def _note(rec: EngineerRunRecord, code: str, *, now: datetime = NOW, total: int = 9):
    return note_skip(
        rec,
        code,
        now=now,
        max_consecutive=3,
        max_total_attempts=total,
        max_elapsed=WEEK,
    )


def test_identical_skips_escalate_at_the_cap() -> None:
    rec = _record()
    assert _note(rec, "engineer_skipped") is None
    assert _note(rec, "engineer_skipped") is None
    esc = _note(rec, "engineer_skipped")
    assert esc is not None
    assert esc.trigger == "identical_cap"
    assert esc.consecutive == 3
    assert rec.skip_episode_total_attempts == 3
    assert rec.skip_episode_first_at == NOW


def test_differing_code_resets_only_the_consecutive_counter() -> None:
    rec = _record()
    _note(rec, "guardrail_claims")
    _note(rec, "guardrail_claims")
    assert rec.consecutive_identical_skips == 2
    _note(rec, "preflight_failed")
    assert rec.consecutive_identical_skips == 1
    # ...but the episode clocks kept running.
    assert rec.skip_episode_total_attempts == 3
    assert rec.skip_episode_first_at == NOW


def test_alternating_reasons_escalate_at_the_total_ceiling() -> None:
    rec = _record()
    esc = None
    for i in range(9):
        esc = _note(rec, "guardrail_claims" if i % 2 == 0 else "preflight_failed")
    assert esc is not None
    assert esc.trigger == "total_ceiling"
    assert rec.consecutive_identical_skips == 1  # alternation never built a run


def test_elapsed_ceiling_escalates_even_without_a_run_of_identical_codes() -> None:
    rec = _record()
    rec.skip_episode_first_at = NOW - timedelta(days=8)
    rec.skip_episode_total_attempts = 1
    esc = _note(rec, "preflight_failed")
    assert esc is not None
    assert esc.trigger == "elapsed_ceiling"


def test_escalation_dedupes_within_an_episode() -> None:
    rec = _record()
    for _ in range(3):
        esc = _note(rec, "engineer_skipped")
    assert esc is not None
    # Same code again in the same episode: no second escalation.
    assert _note(rec, "engineer_skipped") is None


def test_non_skip_attempt_closes_episode_but_preserves_clocks() -> None:
    rec = _record()
    for _ in range(3):
        _note(rec, "engineer_skipped")  # escalates on the third
    note_attempt(rec)
    assert rec.consecutive_identical_skips == 0
    assert rec.last_skip_reason_code is None
    assert rec.skip_episode_escalated_codes == []  # a new episode may escalate
    # Clocks persist across the unsuccessful attempt.
    assert rec.skip_episode_total_attempts == 3
    assert rec.skip_episode_first_at == NOW
    # A fresh stuck sequence escalates again — as a new episode.
    assert _note(rec, "engineer_skipped") is None
    assert _note(rec, "engineer_skipped") is None
    esc = _note(rec, "engineer_skipped")
    assert esc is not None and esc.trigger == "identical_cap"
    assert esc.total_attempts == 6  # the preserved total kept counting


def test_close_episode_clears_every_clock() -> None:
    rec = _record()
    _note(rec, "engineer_skipped")
    _note(rec, "engineer_skipped")
    close_episode(rec)
    assert rec.consecutive_identical_skips == 0
    assert rec.skip_episode_total_attempts == 0
    assert rec.skip_episode_first_at is None
    assert rec.skip_episode_reason_history == []
