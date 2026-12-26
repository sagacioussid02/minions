"""Conflicts on crew PRs (always-busy-crew task 8c).

The crew resolves a merge conflict on a **low-risk** PR without asking, once the
owner has consented to autonomy. A **medium**-risk conflict goes to the owner
until a shadow cohort has recorded how the resolver does; a high-risk one
always does. A branch with a commit the crew did not make is the owner's, and
is never touched.

A resolution is a commit, so it moves the PR's head SHA: CI runs again and the
crew reviews again before any merge (gates 4 and 5 look at the new SHA).

Each look is written to the ledger and the owner is told, like every other
autonomous step. A conflict is looked at once per ``<head>:<base>`` pair, so
nothing is retried or re-asked until one side of the PR moves.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy.gates import HOLD_LABEL, Gate, Mode, Verdict
from minions.autonomy.hold import hold_pr
from minions.autonomy.ledger import ledger_entry
from minions.autonomy.risk import max_risk, not_violations, risk_floor, scope_mismatch
from minions.crews.engineer_runs_store import EngineerRunRecord
from minions.models.decision import Decision, DecisionStatus
from minions.settings.derive import ConsentRead

logger = logging.getLogger(__name__)

ACTION = "conflict_resolution"
CONFLICT_DECISION_ROLE = "conflict_resolution"


def conflict_resolution_pending(
    decisions: Sequence[Decision], *, project: str, pr_number: int | None
) -> bool:
    """A conflict-resolution decision for this PR is already queued.

    Decision-level dedupe (in the spirit of
    ``fix_decision._existing_fix_decision``): the per-record
    ``conflict_blocked_key`` only stamps the record that queued, and each
    executed resolution spawns a fresh record born with the key unset —
    so without this check every hourly pass mints another "Resolve the
    merge conflict" decision for the same PR while one is still
    pending/approved. Once that decision has executed, this returns
    False and a still-dirty PR may queue again.
    """
    if pr_number is None:
        return False
    for d in decisions:
        if d.project != project or d.proposer_role != CONFLICT_DECISION_ROLE:
            continue
        if d.status not in (DecisionStatus.PENDING, DecisionStatus.APPROVED):
            continue
        extras = getattr(d, "model_extra", None) or {}
        if extras.get("existing_pr_number") == pr_number:
            return True
    return False


def decide(
    *,
    risk: str,
    mode: Mode,
    consent: str | ConsentRead | None,
    frozen: bool | None,
    owner_commits: bool | None,
) -> tuple[str, str]:
    """``(outcome, why)``: ``resolve`` (acting), ``would_resolve`` (shadow) or
    ``left_for_owner``. Anything unreadable is the owner's."""
    if owner_commits is None or owner_commits:
        return (
            "left_for_owner",
            "the branch has commits the crew did not make, or could not be read",
        )
    if risk == "high":
        return "left_for_owner", "high-risk change"
    if risk != "low":
        return "left_for_owner", "medium-risk conflicts wait until the shadow cohort has results"
    if frozen is None or frozen:
        return "left_for_owner", "autonomy is frozen for this project"
    if mode == "off":
        return "left_for_owner", "autonomy is switched off"
    if mode == "shadow":
        return "would_resolve", "low risk; shadow mode records instead of acting"
    # The same consent as the merge path (D1): only a *saved* active record
    # resolves live. A ConsentRead collapses derived/unreadable through its
    # gate_state, so neither can read as "active" here.
    gate_state = consent.gate_state if isinstance(consent, ConsentRead) else consent
    if gate_state != "active":
        return "left_for_owner", f"autonomy consent is {gate_state or 'unread'}"
    return "resolve", "low-risk conflict"


def handle_conflicts(
    *,
    tenant_id: str,
    records: Sequence[EngineerRunRecord],
    open_github: Callable[[str], Any],
    mode: Mode,
    planner_risk: Callable[[str], str],
    consent: Callable[[str], ConsentRead | str | None],
    frozen: Callable[[str], bool | None],
    planned_files: Callable[[EngineerRunRecord], list[str] | None],
    # work-orders D6: sibling callables, as in review.shadow_pass.
    planned_work_order: Callable[[EngineerRunRecord], dict[str, Any] | None] = lambda _r: None,
    api_diff: Callable[[EngineerRunRecord], Any | None] = lambda _r: None,
    operator_commits: Callable[[Any, str], bool | None],
    queue_resolution: Callable[[EngineerRunRecord, str], Any],
    # Decision-level dedupe: True when a conflict-resolution decision for
    # this record's PR is already pending/approved (unexecuted).
    resolution_pending: Callable[[EngineerRunRecord], bool] = lambda _r: False,
    save: Callable[[EngineerRunRecord], Any],
    record_activity: Callable[[ActivityEntry], None],
    notify: Callable[[str, str], None],
    set_notify_failed: Callable[[bool], Any],
    extra_globs: Callable[[str], list[str]] = lambda _p: [],
    now: Callable[[], datetime] = lambda: datetime.now(tz=UTC),
) -> dict[str, int]:
    counts = {"resolve": 0, "would_resolve": 0, "left_for_owner": 0, "errors": 0}
    for rec in records:
        if rec.pr_state not in (None, "open") or rec.pr_number is None or rec.dry_run:
            continue
        try:
            gh = open_github(rec.project)
            if gh is None:
                raise RuntimeError("no GitHub client")
            with gh:
                pr = gh.get_pull_request(rec.pr_number)
                if pr.mergeable_state != "dirty":
                    continue
                base_sha = gh.get_branch_ref(pr.base).sha
                key = f"{pr.head_sha}:{base_sha}"
                if rec.conflict_blocked_key == key:
                    continue  # already looked at; nothing has moved since
                files = gh.list_pull_request_files(rec.pr_number, per_page=100)
                owner_commits = operator_commits(gh, pr.head)
                planned = planned_files(rec)
                order = planned_work_order(rec)
                if planned is None and isinstance(order, dict):
                    order_files = order.get("files")
                    if isinstance(order_files, list) and order_files:
                        planned = [str(f) for f in order_files]
                diff = api_diff(rec)
                violations = not_violations(
                    order if isinstance(order, dict) else None,
                    files,
                    removed=getattr(diff, "removed", None),
                )
                if violations and HOLD_LABEL not in list(getattr(pr, "labels", None) or []):
                    # Same hold the assertion guard uses (#620).
                    hold_pr(gh, rec.pr_number, violations)
            floor, why = risk_floor(
                files,
                scope_mismatch=bool(scope_mismatch(planned, files)) or bool(violations),
                extra_globs=extra_globs(rec.project),
            )
            risk = max_risk(planner_risk(rec.decision_id), floor)
            read = consent(rec.project)
            if isinstance(read, ConsentRead):
                rec.consent_read_state = read.record_state
            outcome, reason = decide(
                risk=risk,
                mode=mode,
                consent=read,
                frozen=frozen(rec.project),
                owner_commits=owner_commits,
            )
            already_queued = outcome == "resolve" and resolution_pending(rec)
            if outcome == "resolve" and not already_queued:
                queue_resolution(rec, risk)
            rec.conflict_blocked_key = key
            save(rec)
            verdict = Verdict(
                outcome="left_for_owner",
                effective_risk=risk,
                gates=[
                    Gate("risk", risk == "low", f"{risk} (floor {floor}: {why[0]})"),
                    Gate("decision", outcome != "left_for_owner", reason),
                    *([Gate("scope", False, "; ".join(violations))] if violations else []),
                ],
            )
            record_activity(
                ledger_entry(
                    tenant_id=tenant_id,
                    project=rec.project,
                    decision_id=rec.decision_id,
                    pr_number=rec.pr_number,
                    pr_url=rec.pr_url,
                    head_sha=pr.head_sha,
                    verdict=verdict,
                    shadow=outcome != "resolve",
                    outcome=outcome,
                    action=ACTION,
                    run_suffix="-conflict",
                    undo=(
                        "The resolution is one commit on the PR's own branch; the PR is "
                        "reviewed again before any merge. Close the PR to drop it."
                        if outcome == "resolve"
                        else None
                    ),
                    now=now(),
                )
            )
            counts[outcome] += 1
            if outcome == "resolve" and not already_queued:
                try:
                    notify(
                        f"[minions] The crew is resolving a conflict on PR #{rec.pr_number}",
                        f"PR #{rec.pr_number} in {rec.project} has a merge conflict with its base. "
                        f"It is low risk, so the crew is resolving it on the PR's own branch. "
                        "CI and the crew's review run again on the new commit before any merge.\n\n"
                        f"{rec.pr_url or ''}",
                    )
                except Exception:  # noqa: BLE001
                    logger.warning("conflict notification failed", exc_info=True)
                    set_notify_failed(True)
        except Exception:  # noqa: BLE001 - an unreadable PR is looked at again next pass
            logger.warning("conflict check failed for %s", rec.decision_id, exc_info=True)
            counts["errors"] += 1
    return counts
