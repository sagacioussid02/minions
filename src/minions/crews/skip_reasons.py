"""Stable skip reason codes + repair-episode accounting.

crew-ships-end-to-end D4/D5 (RCA #4 BP-3/BP-7): skips used to travel as
free prose, so nothing downstream could count them. The owner sweep's
retry budget only advanced on non-skip outcomes, which made a *permanent*
skip (a guardrail refusal that will never change) invisible forever: it
never reached ``max_retries_per_pr`` and the escalation written for that
case never fired.

This module is the one vocabulary every skip exit uses:

* ``SkipReasonCode`` — the enumerated codes. Counting is ALWAYS by code,
  never by prose; the prose rides along as the human-readable detail.
* ``classify_engineer_skip`` — the code for an ``EngineerResult``: the
  code the engineer tagged at the skip site when it set one, else a
  deterministic read of the result's structured fields, else a prose
  match for results built by older code, else ``engineer_skipped``.
* The episode accounting (``note_skip`` / ``note_attempt`` /
  ``close_episode``) — pure functions over the retry-state fields on
  ``EngineerRunRecord``, so the owner sweep's escalation rules are
  testable without the sweep.

Episode semantics (D4, as clarified in review): an episode is one stuck
sequence on one PR. A non-skip attempt closes the episode — the
consecutive-identical counter and the per-episode escalation dedupe
reset — but the episode's total-attempt and elapsed clocks PERSIST
across unsuccessful attempts. The episode fully closes (all clocks
clear) only on resolution (the PR heals, merges, or closes) or an
explicit reset.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from minions.crews.engineer import EngineerResult
    from minions.crews.engineer_runs_store import EngineerRunRecord

# Dispatch-level skips (execute_approved, before any run record exists).
DRY_RUN_DECISION = "dry_run_decision"
DOSSIER_MERGE_ELSEWHERE = "dossier_merge_elsewhere"
PLATFORM_INCIDENT_ELSEWHERE = "platform_incident_elsewhere"
WAVE_GATE_WAITING = "wave_gate_waiting"
WAR_ROOM_PARKED = "war_room_parked"
TASKS_NOT_QUEUED = "tasks_not_queued"
RUN_ALREADY_EXISTS = "run_already_exists"
SOURCE_NOT_GITHUB = "source_not_github"
OPEN_PR_CAP = "open_pr_cap"
# An in-place repair whose target PR merged/closed while the decision
# waited: execution is skipped at dispatch, not counted as a repair attempt.
PR_ALREADY_CLOSED = "pr_already_closed"

# Engineer-crew skips (tagged at the skip site in crews/engineer.py).
DECISION_NOT_APPROVED = "decision_not_approved"
GUARDRAIL_ALLOWLIST = "guardrail_allowlist"
NO_ALLOWED_CHANGES = "no_allowed_changes"
GUARDRAIL_CLAIMS = "guardrail_claims"
PREFLIGHT_FAILED = "preflight_failed"
GUARDRAIL_PUBLIC_API = "guardrail_public_api"
# Beta design rule 3: an update to a file the model never read whole.
UNREAD_FILE = "unread_file"
TARGET_BRANCH_MISSING = "target_branch_missing"
BRANCH_HAS_OPERATOR_COMMITS = "branch_has_operator_commits"
HELD_FOR_HUMAN = "held_for_human"
BRANCH_ALREADY_EXISTS = "branch_already_exists"

# Owner-sweep skips.
REPAIR_LEASED = "repair_leased"
REPAIR_HEAD_MOVED = "repair_head_moved"
SWEEP_CAP_REACHED = "sweep_cap_reached"
PROJECT_NOT_ACTIVE = "project_not_active"
AWAITING_OPERATOR = "awaiting_operator"
CONFLICT_UNCHANGED = "conflict_unchanged"
RETRY_CAP_REACHED = "retry_cap_reached"

# Fallback for a skip no site tagged and no rule recognizes. A summary
# that surfaces this code is still naming a reason — never a bare count.
ENGINEER_SKIPPED = "engineer_skipped"
UNSPECIFIED = "unspecified"

SkipReasonCode = Literal[
    "dry_run_decision",
    "dossier_merge_elsewhere",
    "platform_incident_elsewhere",
    "wave_gate_waiting",
    "war_room_parked",
    "tasks_not_queued",
    "run_already_exists",
    "source_not_github",
    "open_pr_cap",
    "pr_already_closed",
    "decision_not_approved",
    "guardrail_allowlist",
    "no_allowed_changes",
    "guardrail_claims",
    "preflight_failed",
    "guardrail_public_api",
    "unread_file",
    "target_branch_missing",
    "branch_has_operator_commits",
    "held_for_human",
    "branch_already_exists",
    "sweep_cap_reached",
    "repair_leased",
    "repair_head_moved",
    "project_not_active",
    "awaiting_operator",
    "conflict_unchanged",
    "retry_cap_reached",
    "engineer_skipped",
    "unspecified",
]

# Prose patterns for results built before skip sites carried codes (and
# for runners injected by other sweeps). Order matters: first match wins,
# most specific first.
_PROSE_CODES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"decision status is .* must be APPROVED"), DECISION_NOT_APPROVED),
    (
        re.compile(r"file allowlist rejected|claim-check retry produced files outside"),
        GUARDRAIL_ALLOWLIST,
    ),
    (re.compile(r"without reading it whole|hadn't read whole"), UNREAD_FILE),
    (re.compile(r"claim check|claim-check"), GUARDRAIL_CLAIMS),
    (re.compile(r"public[- ]api|api guard", re.IGNORECASE), GUARDRAIL_PUBLIC_API),
    (re.compile(r"preflight", re.IGNORECASE), PREFLIGHT_FAILED),
    (re.compile(r"no allowed file changes"), NO_ALLOWED_CHANGES),
    (re.compile(r"no longer exists"), TARGET_BRANCH_MISSING),
    (re.compile(r"operator-authored commits"), BRANCH_HAS_OPERATOR_COMMITS),
    (re.compile(r"held for a human"), HELD_FOR_HUMAN),
    (re.compile(r"already exists; resolve manually"), BRANCH_ALREADY_EXISTS),
]


def classify_engineer_skip(result: EngineerResult) -> str:
    """The stable reason code for an engineer crew skip.

    The engineer's own tag wins. Without one, the result's structured
    fields decide (a guardrail block carries its violations), then the
    known prose shapes, then the generic fallback.
    """
    tagged = getattr(result, "skip_reason_code", None)
    if tagged:
        return str(tagged)
    if getattr(result, "claim_violations", None):
        return GUARDRAIL_CLAIMS
    if getattr(result, "api_violations", None):
        return GUARDRAIL_PUBLIC_API
    if (
        getattr(result, "preflight_attempted", False)
        and getattr(result, "preflight_ok", None) is False
    ):
        return PREFLIGHT_FAILED
    reason = result.skip_reason or ""
    for pattern, code in _PROSE_CODES:
        if pattern.search(reason):
            return code
    return ENGINEER_SKIPPED


# ---------------------------------------------------------------------------
# Repair-episode accounting (owner sweep, D4).
# ---------------------------------------------------------------------------

EscalationTrigger = Literal["identical_cap", "total_ceiling", "elapsed_ceiling"]


@dataclass(frozen=True)
class SkipEscalation:
    """A skip crossed a ceiling: escalate with this trigger + history."""

    trigger: EscalationTrigger
    code: str
    consecutive: int
    total_attempts: int
    first_at: datetime


def note_skip(
    record: EngineerRunRecord,
    code: str,
    *,
    now: datetime,
    max_consecutive: int,
    max_total_attempts: int,
    max_elapsed: timedelta,
) -> SkipEscalation | None:
    """Record one skip on the run record; return an escalation if a
    ceiling was crossed and this (episode, code) has not escalated yet.

    Mutates the record's retry-state fields; the caller persists.
    """
    if record.skip_episode_first_at is None:
        record.skip_episode_first_at = now
    record.skip_episode_total_attempts += 1
    record.skip_episode_reason_history = [*record.skip_episode_reason_history, code][-50:]
    if code == record.last_skip_reason_code:
        record.consecutive_identical_skips += 1
    else:
        record.consecutive_identical_skips = 1
    record.last_skip_reason_code = code

    if code in record.skip_episode_escalated_codes:
        return None  # dedupe: one escalation per (project, PR, code) episode
    trigger: EscalationTrigger | None = None
    if record.consecutive_identical_skips >= max_consecutive:
        trigger = "identical_cap"
    elif record.skip_episode_total_attempts >= max_total_attempts:
        trigger = "total_ceiling"
    elif now - record.skip_episode_first_at >= max_elapsed:
        trigger = "elapsed_ceiling"
    if trigger is None:
        return None
    record.skip_episode_escalated_codes = [*record.skip_episode_escalated_codes, code]
    return SkipEscalation(
        trigger=trigger,
        code=code,
        consecutive=record.consecutive_identical_skips,
        total_attempts=record.skip_episode_total_attempts,
        first_at=record.skip_episode_first_at,
    )


def note_attempt(record: EngineerRunRecord) -> None:
    """A non-skip engineer attempt closes the episode: the consecutive
    counter and the escalation dedupe reset, but the episode's total and
    elapsed clocks persist across the unsuccessful attempt (D4)."""
    record.consecutive_identical_skips = 0
    record.last_skip_reason_code = None
    record.skip_episode_escalated_codes = []


def close_episode(record: EngineerRunRecord) -> None:
    """Resolution or explicit reset: every retry clock clears."""
    note_attempt(record)
    record.skip_episode_total_attempts = 0
    record.skip_episode_first_at = None
    record.skip_episode_reason_history = []


__all__ = [
    "AWAITING_OPERATOR",
    "BRANCH_ALREADY_EXISTS",
    "BRANCH_HAS_OPERATOR_COMMITS",
    "CONFLICT_UNCHANGED",
    "DECISION_NOT_APPROVED",
    "DOSSIER_MERGE_ELSEWHERE",
    "DRY_RUN_DECISION",
    "ENGINEER_SKIPPED",
    "GUARDRAIL_ALLOWLIST",
    "GUARDRAIL_CLAIMS",
    "UNREAD_FILE",
    "GUARDRAIL_PUBLIC_API",
    "HELD_FOR_HUMAN",
    "NO_ALLOWED_CHANGES",
    "OPEN_PR_CAP",
    "PLATFORM_INCIDENT_ELSEWHERE",
    "PR_ALREADY_CLOSED",
    "PREFLIGHT_FAILED",
    "PROJECT_NOT_ACTIVE",
    "RETRY_CAP_REACHED",
    "RUN_ALREADY_EXISTS",
    "SOURCE_NOT_GITHUB",
    "SWEEP_CAP_REACHED",
    "TARGET_BRANCH_MISSING",
    "TASKS_NOT_QUEUED",
    "UNSPECIFIED",
    "WAVE_GATE_WAITING",
    "WAR_ROOM_PARKED",
    "SkipEscalation",
    "SkipReasonCode",
    "classify_engineer_skip",
    "close_episode",
    "note_attempt",
    "note_skip",
]
